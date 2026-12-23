"""Anthropic provider: Claude over the Messages API (streaming, tools, thinking).

Like Asrār's other providers this speaks raw HTTP through the shared transport.
Every request is shaped for the model generation it targets:

- Prompt caching: breakpoints on the last tool definition, the system prompt
  and the newest message, so each round of a tool loop reads the earlier
  rounds from the cache.
- Thinking: when a model's registry entry sets ``reasoning_effort``, Claude
  4.6 and later get adaptive thinking with ``output_config.effort`` and Claude
  3.7–4.5 get a thinking budget. Claude 5 models think by default; they get
  summarized thinking so the UI can show progress.
- Thinking blocks are passed back unchanged, in their original position, on
  the assistant turn that produced them (required during a tool loop).
- Preserved thinking (Claude Fable/Mythos 5.1+, Opus/Sonnet/Haiku 5.5): a
  thinking block is only valid while the history before it is unchanged.
  Requests ask the API to drop invalidated blocks instead of failing, and a
  signature error still strips every thinking block and retries once.
- Forced tool choice and sampling settings only go to models that accept
  them, and ``max_tokens`` is clamped to the model's output limit.
- A ``refusal`` stop reason is a failed attempt, so Asrār's own fallback chain
  takes over instead of treating partial output as an answer.

``complete()`` consumes the same event stream as ``stream_complete()``: long
thinking never trips an HTTP read timeout, and both share one parser.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import AsyncIterator
from urllib.parse import urlparse

import httpx

from core import attachments

from .base import BaseProvider, Message, ProviderCapabilities, ProviderResponse
from .transport import provider_client, provider_error, token_count

API_VERSION = "2023-06-01"
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"
CACHE = {"type": "ephemeral"}
EFFORT_ALIASES = {
    "minimal": "low", "none": "off", "off": "off", "disabled": "off", "disable": "off",
    "extra-high": "xhigh", "x-high": "xhigh", "very-high": "xhigh", "maximum": "max",
}
EFFORTS = ("off", "low", "medium", "high", "xhigh", "max")
THINKING_BUDGETS = {"low": 2048, "medium": 6000, "high": 12000, "xhigh": 20000, "max": 32000}
# Errors sent inside an SSE stream, reported with their HTTP equivalent so
# the orchestrator's retry rules apply to them too.
STREAM_ERROR_STATUS = {
    "overloaded_error": 529, "api_error": 500, "rate_limit_error": 429, "timeout_error": 504,
    "invalid_request_error": 400, "authentication_error": 401, "permission_error": 403,
    "not_found_error": 404, "request_too_large": 413,
}

_MODEL_ID = re.compile(
    r"claude-(?:(?P<family>opus|sonnet|haiku|fable|mythos)-(?P<major>\d+)(?:-(?P<minor>\d{1,2})(?!\d))?"
    r"|(?P<old_major>\d+)(?:-(?P<old_minor>\d)(?!\d))?-(?P<old_family>opus|sonnet|haiku))"
)


@dataclass(frozen=True)
class ModelTraits:
    """What a Claude model accepts, derived from its ID.

    Unknown IDs (a proxy alias, a test double) keep the permissive legacy
    behaviour: nothing model-specific is added and caller settings pass through.
    """

    known: bool = False
    family: str = ""
    version: tuple[int, int] = (0, 0)

    @property
    def adaptive(self) -> bool:
        return self.known and self.version >= (4, 6)

    @property
    def budget_thinking(self) -> bool:
        return self.known and (3, 7) <= self.version < (4, 6)

    @property
    def thinks_by_default(self) -> bool:
        return self.known and self.version >= (5, 0)

    @property
    def preserved_thinking(self) -> bool:
        if not self.known:
            return False
        if self.family in {"fable", "mythos"}:
            return self.version >= (5, 1)
        return self.version >= (5, 5)

    @property
    def sampling(self) -> bool:
        return not self.known or self.version < (4, 7)

    @property
    def forced_tool_choice(self) -> bool:
        return not self.known or self.version < (5, 0)

    @property
    def thinking_display(self) -> bool:
        return self.known and self.version >= (4, 7)

    @property
    def effort_levels(self) -> tuple[str, ...]:
        if not self.adaptive:
            return ()
        if self.version < (4, 7):
            return ("low", "medium", "high", "max")
        return ("low", "medium", "high", "xhigh", "max")

    @property
    def max_output(self) -> int | None:
        if not self.known:
            return None
        if self.version < (3, 5):
            return 4096
        if self.version < (3, 7):
            return 8192
        if self.version >= (4, 6):
            return 128_000
        if self.family == "opus" and self.version < (4, 5):
            return 32_000
        return 64_000


def model_traits(model_id: str) -> ModelTraits:
    match = _MODEL_ID.search((model_id or "").lower())
    if not match:
        return ModelTraits()
    if match.group("family"):
        family, major, minor = match.group("family"), match.group("major"), match.group("minor")
    else:
        family, major, minor = match.group("old_family"), match.group("old_major"), match.group("old_minor")
    return ModelTraits(True, family, (int(major), int(minor or 0)))


def normalize_effort(value) -> str | None:
    effort = str(value or "").strip().lower()
    effort = EFFORT_ALIASES.get(effort, effort)
    return effort if effort in EFFORTS else None


# ─────────────────────────────────────────────────────────────
# Canonical (OpenAI-shaped) messages → Messages API content
# ─────────────────────────────────────────────────────────────

def _thinking_block(block: dict) -> dict | None:
    kind = block.get("type")
    if kind == "thinking" and isinstance(block.get("signature"), str) and block["signature"]:
        return {"type": "thinking", "thinking": block.get("thinking") or "", "signature": block["signature"]}
    if kind == "redacted_thinking" and isinstance(block.get("data"), str) and block["data"]:
        return {"type": "redacted_thinking", "data": block["data"]}
    return None


def _call_input(call: dict) -> dict:
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    arguments = function.get("arguments") if function else None
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            return {"_raw_arguments": arguments}
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    args = call.get("args")
    return args if isinstance(args, dict) else {}


def _tool_use(call: dict) -> dict:
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    return {
        "type": "tool_use",
        "id": call.get("id", ""),
        "name": function.get("name") or call.get("name", ""),
        "input": _call_input(call),
    }


def _assistant_content(message: Message, keep_thinking: bool) -> list[dict]:
    """Rebuild an assistant turn, keeping thinking blocks where they appeared.

    ``message.reasoning`` holds the native block order: full thinking blocks
    plus ``{"type": "text", "chars": n}`` and ``{"type": "tool_use", "id": ...}``
    placeholders whose values come from the canonical message, so tool
    arguments are stored once and any clipping the context manager applied
    still counts.
    """
    if isinstance(message.content, list):  # native blocks, passed through
        return [dict(block) for block in message.content if isinstance(block, dict)
                and (keep_thinking or block.get("type") not in {"thinking", "redacted_thinking"})]
    text = message.content if isinstance(message.content, str) else ""
    calls = {call.get("id", ""): call for call in (message.tool_calls or []) if isinstance(call, dict)}
    order = [block for block in (message.reasoning or []) if isinstance(block, dict)]
    lengths = [block.get("chars") for block in order if block.get("type") == "text"]
    exact = bool(lengths) and all(isinstance(n, int) and n >= 0 for n in lengths) and sum(lengths) == len(text)
    content: list[dict] = []
    offset = 0
    text_placed = False
    for block in order:
        kind = block.get("type")
        if kind in {"thinking", "redacted_thinking"}:
            native = _thinking_block(block)
            if native and keep_thinking:
                content.append(native)
        elif kind == "text":
            if exact:
                piece = text[offset:offset + block["chars"]]
                offset += block["chars"]
            else:
                piece = "" if text_placed else text  # all text at the first text slot
            text_placed = True
            if piece:
                content.append({"type": "text", "text": piece})
        elif kind == "tool_use":
            call = calls.pop(block.get("id", ""), None)
            if call is not None:
                content.append(_tool_use(call))
    if text and not text_placed:
        # No recorded slot: text follows the leading thinking blocks.
        position = 0
        while position < len(content) and content[position]["type"] in {"thinking", "redacted_thinking"}:
            position += 1
        content.insert(position, {"type": "text", "text": text})
    content.extend(_tool_use(call) for call in calls.values())
    return content


def _tool_result(message: Message) -> dict:
    content = message.content
    if not isinstance(content, (str, list)):
        content = str(content)
    block = {"type": "tool_result", "tool_use_id": message.tool_call_id or "", "content": content}
    if isinstance(content, str) and content.startswith("⛔"):
        block["is_error"] = True
    return block


def _user_blocks(content) -> list[dict]:
    if isinstance(content, list):
        return [attachments.to_anthropic(dict(block)) for block in content if isinstance(block, dict)]
    text = content if isinstance(content, str) else str(content or "")
    return [{"type": "text", "text": text}] if text else []


def to_messages(messages: list[Message], keep_thinking: bool = True) -> list[dict]:
    """Messages API turns: one user message per run of tool results (parallel
    calls stay parallel), text after the results in that same message, and
    no empty turns."""
    out: list[dict] = []
    for message in messages:
        if message.role == "tool":
            blocks = [_tool_result(message)]
            role = "user"
        elif message.role == "assistant":
            blocks = _assistant_content(message, keep_thinking)
            role = "assistant"
        else:  # user, or a stray system message carried as user text
            blocks = _user_blocks(message.content)
            if message.role == "system" and blocks:
                blocks = [{"type": "text", "text": "[System note] " + "".join(
                    block.get("text", "") for block in blocks if block.get("type") == "text")}]
            role = "user"
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            previous = out[-1]["content"]
            if role == "user" and blocks[0].get("type") == "tool_result" and any(
                    block.get("type") == "text" for block in previous):
                # A result after user text starts a new turn; keep the pairing valid.
                out.append({"role": role, "content": blocks})
            else:
                previous.extend(blocks)
            continue
        out.append({"role": role, "content": blocks})
    return out


def _strip_thinking(messages: list[dict]) -> list[dict]:
    stripped = []
    for message in messages:
        content = [block for block in message["content"]
                   if block.get("type") not in {"thinking", "redacted_thinking"}]
        if content:
            stripped.append({**message, "content": content})
    return stripped


def _is_signature_error(error: str) -> bool:
    lowered = (error or "").lower()
    return "400" in lowered and "signature" in lowered and "thinking" in lowered


class AnthropicProvider(BaseProvider):
    name = "anthropic"
    capabilities = ProviderCapabilities(
        streaming=True,
        native_tools=True,
        vision=True,
        json_mode=False,
        system_message=True,
        max_context=200000,
        tool_calling_quality=0.95,
        reasoning_quality=0.9,
        speed_score=0.7,
    )

    def __init__(self):
        super().__init__()
        self.api_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.base_url = "https://api.anthropic.com/v1"

    def is_available(self) -> bool:
        return bool(self.api_key)

    def headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def _first_party(self) -> bool:
        return (urlparse(self.base_url).hostname or "").endswith("anthropic.com")

    # Kept for callers and tests that convert canonical messages directly.
    def _to_messages(self, messages: list[Message]) -> list[dict]:
        return to_messages(messages)

    def _to_tools(self, tools: list[dict] | None) -> list[dict] | None:
        if not tools:
            return None
        out = []
        for tool in tools:
            function = tool.get("function", tool)
            out.append({
                "name": function["name"],
                "description": function.get("description", ""),
                "input_schema": function.get("parameters", {"type": "object", "properties": {}}),
            })
        return out

    def build_request(
        self, messages, model_id, system=None, max_tokens=2048, tools=None,
        temperature=None, tool_choice=None, reasoning_effort=None, keep_thinking=True,
    ) -> tuple[dict, dict[str, str]]:
        """The request body and headers for one call (also used by tests)."""
        traits = model_traits(model_id)
        if traits.max_output:
            max_tokens = max(1, min(int(max_tokens or 0) or 4096, traits.max_output))
        body: dict = {"model": model_id, "max_tokens": max_tokens,
                      "messages": to_messages(messages, keep_thinking=keep_thinking)}
        headers = self.headers()

        effort = normalize_effort(reasoning_effort)
        thinking: dict | None = None
        output_config: dict = {}
        if traits.adaptive and (traits.thinks_by_default or (effort and effort != "off")):
            thinking = {"type": "adaptive"}
            if traits.thinking_display:
                thinking["display"] = "summarized"
            if effort == "off":
                effort = "low"  # thinking can't be switched off on every Claude 5 model
            if effort:
                levels = traits.effort_levels
                output_config["effort"] = effort if effort in levels else ("high" if effort == "xhigh" else "medium")
        elif traits.budget_thinking and effort and effort != "off":
            budget = THINKING_BUDGETS[effort]
            cap = traits.max_output or 64_000
            body["max_tokens"] = min(cap, max(body["max_tokens"], budget + 4096))
            budget = min(budget, body["max_tokens"] - 1024)
            if budget >= 1024:
                thinking = {"type": "enabled", "budget_tokens": budget}
        if thinking and traits.preserved_thinking and self._first_party():
            thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
            headers["anthropic-beta"] = THINKING_BINDING_BETA
        if thinking:
            body["thinking"] = thinking
        if output_config:
            body["output_config"] = output_config
        thinking_active = bool(thinking) or traits.thinks_by_default

        if system:
            body["system"] = [{"type": "text", "text": system, "cache_control": dict(CACHE)}]
        anthropic_tools = self._to_tools(tools)
        if anthropic_tools:
            anthropic_tools[-1]["cache_control"] = dict(CACHE)
            body["tools"] = anthropic_tools
            if tool_choice == "required" and traits.forced_tool_choice and not thinking_active:
                body["tool_choice"] = {"type": "any"}
        if temperature is not None and traits.sampling and not thinking_active:
            body["temperature"] = temperature
        # Newest message: the conversation so far becomes a cache read next round.
        if body["messages"]:
            last = body["messages"][-1]["content"]
            for block in reversed(last):
                if block.get("type") not in {"thinking", "redacted_thinking"} and not (
                        block.get("type") == "text" and not block.get("text")):
                    block["cache_control"] = dict(CACHE)
                    break
        return body, headers

    async def complete(
        self,
        messages,
        model_id,
        system=None,
        max_tokens=2048,
        stream=False,
        tools=None,
        temperature=None,
        tool_choice=None,
        reasoning_effort=None,
        **_ignored,
    ) -> ProviderResponse:
        response = None
        async for event in self.stream_complete(
            messages, model_id, system=system, max_tokens=max_tokens, tools=tools,
            temperature=temperature, tool_choice=tool_choice, reasoning_effort=reasoning_effort,
        ):
            if event.get("type") == "done":
                response = event["response"]
        return response or ProviderResponse(
            content="", model_id=model_id, provider=self.name, success=False,
            error="Provider error: the stream ended without a response",
        )

    async def stream_complete(
        self,
        messages,
        model_id,
        system=None,
        max_tokens=2048,
        tools=None,
        temperature=None,
        tool_choice=None,
        reasoning_effort=None,
        **_ignored,
    ) -> AsyncIterator[dict]:
        keep_thinking = True
        for attempt in range(2):
            body, headers = self.build_request(
                messages, model_id, system=system, max_tokens=max_tokens, tools=tools,
                temperature=temperature, tool_choice=tool_choice,
                reasoning_effort=reasoning_effort, keep_thinking=keep_thinking,
            )
            body["stream"] = True
            emitted = False
            final = None
            async for event in self._stream(body, headers, model_id):
                if event.get("type") == "done":
                    final = event
                    break
                if event.get("type") in {"token", "tool_call_delta"}:
                    emitted = True
                yield event
            response = final["response"] if final else None
            if (attempt == 0 and response is not None and not response.success and not emitted
                    and keep_thinking and _is_signature_error(response.error or "")):
                # History changed under a thinking block the API would not drop:
                # answer this request without earlier reasoning (one retry).
                keep_thinking = False
                continue
            if final is not None:
                yield final
            return

    async def _stream(self, body: dict, headers: dict, model_id: str) -> AsyncIterator[dict]:
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        order: list[dict] = []
        blocks: dict[int, dict] = {}
        usage: dict = {}
        finish_reason = None
        stop_details = None
        served_model = model_id
        bad_tool_json = False
        try:
            async with provider_client(self.name, self.base_url, headers) as client:
                async with client.stream("POST", f"{self.base_url}/messages", headers=headers, json=body) as resp:
                    if resp.is_error:
                        await resp.aread()
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        kind = event.get("type", "")
                        if kind == "message_start":
                            message = event.get("message") or {}
                            usage.update(message.get("usage") or {})
                            served_model = message.get("model") or served_model
                            yield {"type": "progress"}
                        elif kind == "message_delta":
                            usage.update(event.get("usage") or {})
                            delta = event.get("delta") or {}
                            finish_reason = delta.get("stop_reason") or finish_reason
                            stop_details = delta.get("stop_details") or stop_details
                        elif kind == "ping":
                            yield {"type": "progress"}
                        elif kind == "error":
                            error = event.get("error") or {}
                            status = STREAM_ERROR_STATUS.get(error.get("type"), 500)
                            detail = str(error.get("message") or error.get("type") or "stream error")[:400]
                            raise _StreamError(f"Provider HTTP {status}: {detail}")
                        elif kind == "content_block_start":
                            index = event.get("index", len(blocks))
                            block = dict(event.get("content_block") or {})
                            if block.get("type") == "tool_use":
                                block["partial_json"] = ""
                            elif block.get("type") == "thinking":
                                block.setdefault("thinking", "")
                                block.setdefault("signature", "")
                            blocks[index] = block
                            if block.get("type") == "text" and block.get("text"):
                                text_parts.append(block["text"])
                                yield {"type": "token", "text": block["text"]}
                        elif kind == "content_block_delta":
                            index = event.get("index", max(blocks) if blocks else 0)
                            block = blocks.get(index)
                            delta = event.get("delta") or {}
                            dtype = delta.get("type")
                            if dtype == "text_delta":
                                token = delta.get("text", "")
                                if block is not None:
                                    block["text"] = block.get("text", "") + token
                                text_parts.append(token)
                                if token:
                                    yield {"type": "token", "text": token}
                            elif dtype == "input_json_delta" and block is not None:
                                block["partial_json"] += delta.get("partial_json", "")
                            elif dtype == "thinking_delta" and block is not None:
                                piece = delta.get("thinking", "")
                                block["thinking"] = block.get("thinking", "") + piece
                                yield {"type": "reasoning", "text": piece} if piece else {"type": "progress"}
                            elif dtype == "signature_delta" and block is not None:
                                block["signature"] = block.get("signature", "") + delta.get("signature", "")
                                yield {"type": "progress"}
                        elif kind == "content_block_stop":
                            index = event.get("index", max(blocks) if blocks else 0)
                            block = blocks.get(index)
                            if block is None:
                                continue
                            btype = block.get("type")
                            if btype == "tool_use":
                                raw = block.get("partial_json") or ""
                                try:
                                    args = json.loads(raw) if raw else (block.get("input") or {})
                                except json.JSONDecodeError:
                                    bad_tool_json = True  # cut off mid-call: never run partial arguments
                                    continue
                                tool_calls.append({"id": block.get("id", ""), "name": block.get("name", ""), "args": args})
                                order.append({"type": "tool_use", "id": block.get("id", "")})
                                yield {
                                    "type": "tool_call_delta", "index": len(tool_calls) - 1,
                                    "id": block.get("id", ""), "name": block.get("name", ""), "arguments": raw,
                                }
                            elif btype == "text":
                                order.append({"type": "text", "chars": len(block.get("text", ""))})
                            elif btype in {"thinking", "redacted_thinking"}:
                                native = _thinking_block(block)
                                if native:
                                    order.append(native)
        except Exception as exc:
            message = str(exc) if isinstance(exc, _StreamError) else provider_error(exc)
            yield {"type": "done", "response": ProviderResponse(
                content="", model_id=model_id, provider=self.name, success=False,
                error=message if message.startswith("Provider") else f"Provider error: {message}",
                **_usage_fields(usage),
            )}
            return

        if bad_tool_json:
            yield {"type": "done", "response": ProviderResponse(
                content="", model_id=model_id, provider=self.name, success=False,
                error=("Provider error: completion stopped with length" if finish_reason == "max_tokens"
                       else "Provider error: incomplete tool arguments"),
                finish_reason=finish_reason, **_usage_fields(usage),
            )}
            return
        text = "".join(text_parts)
        reasoning = order if any(block.get("type") in {"thinking", "redacted_thinking"} for block in order) else None
        if finish_reason == "refusal":
            category = (stop_details or {}).get("category") if isinstance(stop_details, dict) else None
            yield {"type": "done", "response": ProviderResponse(
                content="", model_id=model_id, provider=self.name, success=False,
                error=f"Provider refusal: {served_model} declined this request"
                      + (f" ({category})" if category else "") + ".",
                finish_reason=finish_reason, **_usage_fields(usage),
            )}
            return
        yield {"type": "done", "response": ProviderResponse(
            content=text,
            model_id=model_id,
            provider=self.name,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            reasoning=reasoning,
            **_usage_fields(usage),
        )}


class _StreamError(Exception):
    pass


def _usage_fields(usage: dict) -> dict:
    """Total prompt size (uncached + cache reads + cache writes), like other providers report."""
    uncached = token_count(usage.get("input_tokens"))
    read = token_count(usage.get("cache_read_input_tokens"))
    written = token_count(usage.get("cache_creation_input_tokens"))
    return {
        "input_tokens": uncached + read + written,
        "output_tokens": token_count(usage.get("output_tokens")),
        "cache_read_tokens": read,
        "cache_write_tokens": written,
    }
