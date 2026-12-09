"""
Orchestrator — circuit breaker, retry/backoff, and concurrent tool
execution for the agent loop.
backend/core/orchestrator.py

This used to be a passthrough scaffold that wrapped agent.run_task()
and did nothing else — every route imported agent directly, so nothing
ever called it. That's the same "note nobody reads" problem fixed
elsewhere in this codebase: a module that looks like a feature but isn't
wired to anything is functionally not a feature. This version has three
real jobs and is imported directly by agent.py's and chat.py's model
loops, not left as unused dead code:

  1. Circuit breaker per provider — after repeated consecutive failures,
     stop trying that provider for a cooldown window instead of paying
     full request latency to fail every single time. Automatically
     half-opens after the cooldown to test recovery, and backs off
     further (up to a cap) if the trial fails again.

  2. Retry with backoff for transient provider errors (429 rate limits,
     502/503/504/529, failed connections) on the SAME model before giving
     up on it and falling back to a lower-priority model — a rate-limit
     blip shouldn't demote the whole request to a worse model. When the
     provider says how long to wait (Retry-After, "try again in 3.7s"),
     that wait is honoured up to 30s per retry and 60s per request; only
     the model call is re-sent, so this is safe even after tools ran.
     Non-retryable errors (400/401/403/404) return immediately; retrying
     those just wastes time for the same answer.

  3. Concurrent execution of independent read-only tool calls
     (search_code, read_file, list_dir, web_search, fetch_page,
     diagnose_system) via asyncio.gather, while mutating tools
     (write_file, edit_file, run_command, run_tests, execute_code,
     create_project, update_plan) still run strictly in order — nothing
     that depends on a previous tool's side effect can race against it.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass


# ─────────────────────────────────────────────────────────────
# Circuit breaker
# ─────────────────────────────────────────────────────────────

FAILURE_THRESHOLD = 3        # consecutive failures before opening the circuit
BASE_COOLDOWN_SECONDS = 30.0  # initial time to wait before a half-open trial
BACKOFF_MULTIPLIER = 2.0      # cooldown grows each time a half-open trial fails
MAX_COOLDOWN_SECONDS = 300.0  # 5 minutes, cap on how long a provider stays skipped


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    state: str = "closed"        # closed | open | half_open
    opened_at: float = 0.0
    cooldown: float = BASE_COOLDOWN_SECONDS


_circuits: dict[str, _CircuitState] = {}


def _get_circuit(provider_name: str) -> _CircuitState:
    return _circuits.setdefault(provider_name, _CircuitState())


def is_available(provider_name: str) -> bool:
    """Whether the circuit breaker will allow a call to this provider right
    now. Independent of provider.is_available(), which only checks whether
    an API key is configured -- this tracks live failure behavior."""
    c = _get_circuit(provider_name)
    if c.state == "closed":
        return True
    if c.state == "open":
        if time.monotonic() - c.opened_at >= c.cooldown:
            c.state = "half_open"
            return True
        return False
    return True  # half_open: let exactly one trial through


def record_success(provider_name: str) -> None:
    c = _get_circuit(provider_name)
    c.consecutive_failures = 0
    c.state = "closed"
    c.cooldown = BASE_COOLDOWN_SECONDS


def record_failure(provider_name: str) -> None:
    c = _get_circuit(provider_name)
    c.consecutive_failures += 1
    if c.state == "half_open":
        c.cooldown = min(c.cooldown * BACKOFF_MULTIPLIER, MAX_COOLDOWN_SECONDS)
        c.state = "open"
        c.opened_at = time.monotonic()
    elif c.consecutive_failures >= FAILURE_THRESHOLD:
        c.state = "open"
        c.opened_at = time.monotonic()


def circuit_status(provider_name: str) -> dict:
    c = _get_circuit(provider_name)
    return {
        "provider": provider_name,
        "state": c.state,
        "consecutive_failures": c.consecutive_failures,
        "cooldown_seconds": c.cooldown,
    }


def reset_circuit(provider_name: str) -> None:
    """Force a provider back to a clean closed state. Used by tests, and
    available for an admin/debug endpoint if one's ever wired up."""
    _circuits[provider_name] = _CircuitState()


# ─────────────────────────────────────────────────────────────
# Retry with backoff for transient provider errors
# ─────────────────────────────────────────────────────────────

_RETRYABLE_STATUS = {"429", "500", "502", "503", "504", "529"}
# Rate limited (429) or overloaded (503, Anthropic's 529): when the provider
# says how long to wait, the same request will usually succeed after it.
_RATE_LIMIT_STATUS = {"429", "503", "529"}
_STATUS_RE = re.compile(r"Provider HTTP (\d+)")
_RETRY_AFTER_RE = re.compile(r"retry-after=(\d+(?:\.\d+)?)")
# "Please try again in 3.7125s" (Groq, OpenAI), "try again in 1m30.5s",
# "Please retry in 27.1s" (Gemini), "try again in 120ms".
_TRY_AGAIN_RE = re.compile(r"(?:try again|retry) in\s+((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s)\s*)+)", re.IGNORECASE)
_DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)", re.IGNORECASE)
_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
# The connection was never established, so nothing was generated or billed.
# The connection failed or dropped. Retried only before any output reached the
# user (see stream_with_retry), so a re-send never duplicates a reply or tool.
_CONNECT_RE = re.compile(r"\b(?:Connect(?:Timeout|Error)|ReadError|RemoteProtocolError)\b|stream ended before completion")

MAX_SERVER_WAIT_SECONDS = 30.0  # a longer requested wait is a spent quota: fail over instead
MAX_RETRY_WAIT_SECONDS = 60.0   # total time one model request may spend waiting to retry
MAX_RATE_LIMIT_RETRIES = 8
MAX_CONNECT_RETRIES = 1


def is_provider_error(text: str) -> bool:
    return isinstance(text, str) and text.strip().startswith(("Provider HTTP", "Provider error:"))


def server_wait_seconds(text: str) -> float | None:
    """How long the provider asked us to wait: its Retry-After header or a
    "try again in 3.7s" hint in the message. With both, the longer wins
    (headers are rounded, and either may be the stricter one)."""
    if not isinstance(text, str):
        return None
    waits = []
    header = _RETRY_AFTER_RE.search(text)
    if header:
        waits.append(float(header.group(1)))
    hint = _TRY_AGAIN_RE.search(text)
    if hint:
        waits.append(sum(float(amount) * _UNIT_SECONDS[unit.lower()]
                         for amount, unit in _DURATION_PART_RE.findall(hint.group(1))))
    return max(waits) if waits else None


def retry_kind(text: str) -> str | None:
    """Why a failed model request may be re-sent unchanged, or None.

    "rate_limit": 429/503/529 with a wait hint; "connect": the connection
    failed; "transient": any other retryable HTTP status."""
    if not is_provider_error(text):
        return None
    status = _STATUS_RE.search(text)
    if status is None:
        return "connect" if _CONNECT_RE.search(text) else None
    if status.group(1) not in _RETRYABLE_STATUS:
        return None
    if status.group(1) in _RATE_LIMIT_STATUS and server_wait_seconds(text) is not None:
        return "rate_limit"
    return "transient"


def is_retryable_error(text: str) -> bool:
    return retry_kind(text) is not None


def retry_delay_seconds(attempt: int, text: str = "") -> float:
    """Exponential backoff (1s, 2s, 4s, then 8s), or the provider's own wait
    when it asked for a longer one, capped at MAX_SERVER_WAIT_SECONDS."""
    backoff = min(2 ** attempt, 8)
    hint = server_wait_seconds(text)
    if hint is None:
        return backoff
    return min(max(hint, backoff), MAX_SERVER_WAIT_SECONDS)


class RetryBudget:
    """Whether one model request may be re-sent unchanged, and after how long.

    Re-sending only repeats the model call (never a tool), so it is safe even
    after tools ran. Rate limits with a short requested wait are retried until
    MAX_RETRY_WAIT_SECONDS of waiting; a longer wait means a quota is spent,
    so the caller should fail over (or stop) instead of sitting on it. A failed
    connection is retried once; other transient errors get ``max_retries``.
    """

    def __init__(self, max_retries: int):
        self.max_retries = max_retries
        self.retries = 0
        self.waited = 0.0
        self._used: dict[str, int] = {}

    def next_delay(self, text: str) -> float | None:
        kind = retry_kind(text)
        if kind is None:
            return None
        used = self._used.get(kind, 0)
        if kind == "rate_limit":
            if server_wait_seconds(text) > MAX_SERVER_WAIT_SECONDS or used >= MAX_RATE_LIMIT_RETRIES:
                return None
        elif used >= (MAX_CONNECT_RETRIES if kind == "connect" else self.max_retries):
            return None
        delay = retry_delay_seconds(self.retries, text)
        if self.waited + delay > MAX_RETRY_WAIT_SECONDS:
            return None
        self._used[kind] = used + 1
        self.retries += 1
        self.waited += delay
        return delay


async def _sleep(seconds: float) -> None:
    """The retry wait; tests replace it to check the delay without waiting."""
    await asyncio.sleep(seconds)


def retry_event(budget: RetryBudget, delay: float, error: str) -> dict:
    return {"type": "retry", "attempt": budget.retries, "delay": round(delay, 2),
            "kind": retry_kind(error), "error": error}


async def call_with_retry(fn, *, max_retries: int = 2, on_retry=None):
    """Call an async no-arg callable returning (text, tool_calls) -- the
    same shape as _llm_call_with_tools. Re-sends it while RetryBudget allows,
    then returns whatever the last attempt produced so the caller's existing
    fallback-to-next-model logic still runs unchanged."""
    budget = RetryBudget(max_retries)
    while True:
        text, tool_calls = await fn()
        if tool_calls:
            return text, tool_calls
        delay = budget.next_delay(text)
        if delay is None:
            return text, tool_calls
        if on_retry:
            on_retry(budget.retries - 1, delay, text)
        await _sleep(delay)


async def stream_with_retry(
    stream_fn, *, max_retries: int = 1, first_event_timeout: float = 15,
    idle_timeout: float = 45, **kwargs,
):
    """Retry transient failures only before any output has been exposed.

    Replaying after a token/tool delta would duplicate output. After output,
    surface the failure to the caller instead. Before each wait this yields
    {"type": "retry", "attempt", "delay", "kind", "error"} so callers can say
    why the reply is paused.
    """
    budget = RetryBudget(max_retries)
    while True:
        emitted = False
        retry_error = None
        delay = None
        stream = stream_fn(**kwargs)
        loop = asyncio.get_running_loop()
        first_output_deadline = loop.time() + first_event_timeout
        try:
            while True:
                try:
                    timeout = idle_timeout if emitted else max(0, first_output_deadline - loop.time())
                    event = await asyncio.wait_for(anext(stream), timeout=timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    waited = idle_timeout if emitted else first_event_timeout
                    raise TimeoutError(f"the model sent nothing for {round(waited)}s (timed out)") from None
                if event.get("type") in {"progress", "reasoning"} and not emitted:
                    first_output_deadline = loop.time() + first_event_timeout
                response = event.get("response") if event.get("type") == "done" else None
                if response is not None and not response.success and not emitted:
                    delay = budget.next_delay(response.error or "")
                    if delay is not None:
                        retry_error = response.error
                        break
                if ((event.get("type") == "token" and event.get("text"))
                        or (event.get("type") == "tool_call_delta" and any(
                            event.get(key) for key in ("id", "name", "arguments")))):
                    emitted = True
                yield event
        finally:
            await stream.aclose()
        if retry_error is None:
            return
        yield retry_event(budget, delay, retry_error)
        await _sleep(delay)


# ─────────────────────────────────────────────────────────────
# Concurrent tool execution
# ─────────────────────────────────────────────────────────────

READ_ONLY_TOOLS = {
    "read_file", "list_dir", "web_search", "fetch_page",
    "diagnose_system", "search_code", "find_files",
    "git_status", "git_diff", "git_log",
    "list_processes", "inspect_process",
    "semantic_search",
    "list_skills", "use_skill", "list_models",
}


async def run_tool_calls(tool_calls: list[dict], call_tool_fn, parallel_safe=None) -> list[str]:
    """Execute one turn's tool calls. Consecutive read-only calls run
    concurrently via asyncio.gather; anything else (write_file, edit_file,
    run_command, run_tests, execute_code, create_project, update_plan)
    runs strictly in order, both relative to each other and relative to
    surrounding read-only batches, so a write can't race a read of the
    same file and two writes can't race each other.

    call_tool_fn(name, args, index) -> awaitable[str]. `index` is this
    call's position in the original tool_calls list — pass a closure with
    conversation_id already bound. The index lets a caller capture a
    per-call side effect (e.g. a diff produced by that specific write)
    at the moment that call actually executes, rather than trying to
    recover it after the whole batch finishes, when a later call may have
    already overwritten whatever single-slot state held it.

    Returns results in the SAME order as tool_calls, regardless of which
    ones ran concurrently, so callers can zip them back to tool_use ids.
    """
    safe = parallel_safe or (lambda call: call["name"] in READ_ONLY_TOOLS)
    results: list[str | None] = [None] * len(tool_calls)
    i = 0
    while i < len(tool_calls):
        if safe(tool_calls[i]):
            batch_start = i
            batch = []
            while i < len(tool_calls) and safe(tool_calls[i]):
                batch.append((i, tool_calls[i]))
                i += 1
            batch_results = await asyncio.gather(
                *(call_tool_fn(tc["name"], tc["args"], idx) for idx, tc in batch)
            )
            for (idx, _tc), r in zip(batch, batch_results):
                results[idx] = r
        else:
            results[i] = await call_tool_fn(tool_calls[i]["name"], tool_calls[i]["args"], i)
            i += 1
    return results



# ─────────────────────────────────────────────────────────────
# Speculative dual-model race (fast_chat / simple tasks)
# Fire top-2 candidates; first useful text or tool response wins.
# ─────────────────────────────────────────────────────────────

async def race_models(
    callables: list,
    *,
    timeout: float = 25.0,
) -> tuple[int, object]:
    """
    callables: list of zero-arg async callables each returning a result.
    Returns (winner_index, result). Waits past failed/empty completions for a
    useful answer, then cancels and drains the losers. Each callable is invoked
    once, including when the race times out or every candidate fails.
    """
    if not callables:
        raise ValueError("race_models requires at least one callable")
    tasks = [asyncio.create_task(fn()) for fn in callables]
    pending = set(tasks)
    deadline = asyncio.get_running_loop().time() + timeout
    fallback = None
    failures = []
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                timeout=max(0, deadline - asyncio.get_running_loop().time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                if fallback is not None:
                    return fallback
                raise TimeoutError("Speculative model race timed out")
            for i, task in enumerate(tasks):
                if task not in done or task.cancelled():
                    continue
                try:
                    result = task.result()
                except Exception as exc:
                    failures.append(exc)
                    continue
                if not isinstance(result, tuple):
                    return i, result
                text = result[0] if result else None
                if len(result) >= 2 and result[1]:
                    return i, result
                if isinstance(text, str) and text.strip() and not is_provider_error(text):
                    return i, result
                if fallback is None:
                    fallback = (i, result)
        if fallback is not None:
            return fallback
        if failures:
            raise failures[0]
        raise RuntimeError("All speculative model calls were cancelled")
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
