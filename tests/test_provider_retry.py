"""A rate-limited or unreachable provider: the same model request is re-sent
after the wait the provider asked for, without re-running any tool
(scripted model, patched sleep, no network)."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from core import agent, orchestrator  # noqa: E402
from evals import runner  # noqa: E402
from providers.base import ProviderCapabilities, ProviderResponse  # noqa: E402
from tools import bash_session  # noqa: E402

# The error the first groq-code eval run actually hit, minus the org id.
GROQ_429 = ("Provider HTTP 429 (retry-after=4): Rate limit reached for model `openai/gpt-oss-120b` "
            "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 5007, Requested 3488. "
            "Please try again in 3.7125s. Need more tokens?")
DAILY_429 = ("Provider HTTP 429: Rate limit reached for model `openai/gpt-oss-120b` on tokens per day (TPD): "
             "Limit 200000, Used 199000, Requested 3488. Please try again in 7m12.48s.")
CONNECT_TIMEOUT = "Provider error: ConnectTimeout"

FIXED = "def add(a, b):\n    return a + b\n"
WRITE = {"id": "w1", "name": "write_file", "args": {"path": "calc.py", "content": FIXED, "overwrite": True}}
VERIFY = {"id": "r1", "name": "run_command", "args": {"command": "python3 test_calc.py"}}
TASK = {
    "name": "fix-add",
    "prompt": "Fix the bug in calc.py so add() returns the sum.",
    "files": {
        "calc.py": "def add(a, b):\n    return a - b\n",
        "test_calc.py": "import calc\nassert calc.add(2, 3) == 5\n",
    },
    "checks": [
        {"type": "command", "run": "python3 test_calc.py", "expect_exit": 0},
        {"type": "unchanged", "path": "test_calc.py"},
    ],
}


class ScriptedProvider:
    """Plays one step per model request: a tool call (dict), a failed request
    (a "Provider ..." error string) or a final answer (any other string)."""

    capabilities = ProviderCapabilities()

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def is_available(self):
        return True

    async def stream_complete(self, **kwargs):
        self.requests.append(kwargs["messages"])
        step = self.steps.pop(0)
        if isinstance(step, str) and step.startswith("Provider"):
            yield {"type": "done", "response": ProviderResponse("", "scripted", "groq", success=False, error=step)}
            return
        response = ProviderResponse(content="", model_id="scripted", provider="groq")
        if isinstance(step, dict):
            response.tool_calls = [step]
        else:
            response.content = step
            yield {"type": "token", "text": step}
        yield {"type": "done", "response": response}


class AgentRetryTest(unittest.IsolatedAsyncioTestCase):
    """End to end through the eval runner: real tools in a throwaway workspace."""

    async def run_task(self, provider):
        orchestrator.reset_circuit("groq")
        sleep = AsyncMock()
        with patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             patch.object(agent, "get_provider", return_value=provider), \
             patch.object(orchestrator, "_sleep", sleep):
            report = await runner.run_suite([TASK], "groq-code")
        self.assertFalse(bash_session._sessions, "a run left a shell running")
        return report["results"][0], sleep

    async def test_rate_limit_after_a_tool_waits_and_resends_the_same_request(self):
        provider = ScriptedProvider(WRITE, GROQ_429, VERIFY, "Fixed calc.py.")
        result, sleep = await self.run_task(provider)

        self.assertTrue(result["passed"], result)
        self.assertFalse(result["incomplete"])
        sleep.assert_awaited_once_with(4.0)  # the longer of retry-after=4 and "try again in 3.7125s"
        self.assertEqual(result["tools"], ["write_file", "run_command"])  # nothing ran twice
        self.assertEqual(len(provider.requests), 4)
        self.assertEqual(provider.requests[2], provider.requests[1])  # the retry is the same request
        self.assertEqual(len(result["notices"]), 1)
        self.assertIn("is rate-limited; retrying in 4s", result["notices"][0])

    async def test_connect_timeout_is_retried_once(self):
        provider = ScriptedProvider(WRITE, CONNECT_TIMEOUT, VERIFY, "Fixed calc.py.")
        result, sleep = await self.run_task(provider)

        self.assertTrue(result["passed"], result)
        sleep.assert_awaited_once_with(1)
        self.assertEqual(result["tools"], ["write_file", "run_command"])
        self.assertIn("could not be reached; retrying in 1s", result["notices"][0])

    async def test_dropped_connection_resumes_the_turn_without_replaying_tools(self):
        # The stream-level retry gives up after a second connect timeout, but the tool
        # result is already in the history, so the turn resumes by re-calling the model
        # (never re-running write_file) and finishes. A flaky tunnel no longer discards work.
        provider = ScriptedProvider(WRITE, CONNECT_TIMEOUT, CONNECT_TIMEOUT, VERIFY, "Fixed calc.py.")
        result, sleep = await self.run_task(provider)

        self.assertTrue(result["passed"], result)
        self.assertFalse(result["incomplete"])
        self.assertNotIn("automatic replay was stopped", result["response"])
        self.assertEqual(result["tools"], ["write_file", "run_command"])  # write_file ran once, not replayed
        self.assertEqual(len(provider.requests), 5)
        self.assertTrue(any("Resuming where it left off" in notice for notice in result["notices"]))

    async def test_resume_budget_is_bounded_then_stops_without_replaying_tools(self):
        # Once the resume budget is spent, it still stops honestly rather than looping
        # forever or falling over to a model that would replay the mutating tool.
        provider = ScriptedProvider(WRITE, CONNECT_TIMEOUT, CONNECT_TIMEOUT, CONNECT_TIMEOUT, CONNECT_TIMEOUT)
        with patch.dict(os.environ, {"ASRAR_MAX_TURN_RESUMES": "1"}):
            result, sleep = await self.run_task(provider)

        self.assertTrue(result["incomplete"])
        self.assertIn("automatic replay was stopped", result["response"])
        self.assertEqual(result["tools"], ["write_file"])  # still never replayed
        self.assertEqual(len(provider.requests), 5)  # write + 2 timeouts, resume, 2 more timeouts

    async def test_spent_quota_is_not_waited_for(self):
        provider = ScriptedProvider(WRITE, DAILY_429)
        result, sleep = await self.run_task(provider)

        self.assertTrue(result["incomplete"])
        self.assertIn("automatic replay was stopped", result["response"])
        self.assertIn("7m12.48s", result["response"])  # the user sees when to try again
        sleep.assert_not_awaited()
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(result["notices"], [])


class ServerWaitTest(unittest.TestCase):
    def test_wait_hints(self):
        cases = {
            GROQ_429: 4.0,
            "Provider HTTP 429: Please try again in 3.7125s.": 3.7125,
            "Provider HTTP 429: Please try again in 1m30.5s.": 90.5,
            "Provider HTTP 429: Please try again in 120ms.": 0.12,
            "Provider HTTP 429: Please retry in 27.1s.": 27.1,
            "Provider HTTP 529 (retry-after=2): Overloaded": 2.0,
            "Provider HTTP 429: slow down": None,
            None: None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                wait = orchestrator.server_wait_seconds(text)
                if expected is None:
                    self.assertIsNone(wait)
                else:
                    self.assertAlmostEqual(wait, expected)

    def test_retry_kinds(self):
        cases = {
            GROQ_429: "rate_limit",
            "Provider HTTP 503 (retry-after=1)": "rate_limit",
            "Provider HTTP 429: slow down": "transient",
            "Provider HTTP 502": "transient",
            CONNECT_TIMEOUT: "connect",
            "Provider error: Provider error: ConnectError": "connect",
            "Provider error: ReadTimeout": None,
            "Provider HTTP 401: invalid key": None,
            "ConnectTimeout": None,  # not a provider error
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(orchestrator.retry_kind(text), expected)


class RetryBudgetTest(unittest.TestCase):
    def delays(self, errors, max_retries=1):
        budget = orchestrator.RetryBudget(max_retries)
        found = []
        for error in errors:
            delay = budget.next_delay(error)
            if delay is None:
                break
            found.append(delay)
        return found

    def test_rate_limits_keep_retrying_within_the_total_wait(self):
        delays = self.delays(["Provider HTTP 429 (retry-after=20)"] * 10)
        self.assertEqual(delays, [20.0, 20.0, 20.0])
        self.assertLessEqual(sum(delays), orchestrator.MAX_RETRY_WAIT_SECONDS)

    def test_short_hints_back_off(self):
        self.assertEqual(self.delays(["Provider HTTP 429: try again in 0.5s"] * 4), [1, 2, 4, 8])

    def test_long_requested_wait_is_not_retried(self):
        self.assertEqual(self.delays([DAILY_429]), [])

    def test_connect_errors_are_retried_once(self):
        self.assertEqual(self.delays([CONNECT_TIMEOUT] * 3, max_retries=5), [1])

    def test_other_errors_keep_max_retries(self):
        self.assertEqual(self.delays(["Provider HTTP 502"] * 5, max_retries=2), [1, 2])
        self.assertEqual(self.delays(["Provider HTTP 401"]), [])


class CallWithRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_buffered_call_honours_rate_limit_waits(self):
        replies = ["Provider HTTP 429 (retry-after=2)"] * 3 + ["ok"]
        fn = AsyncMock(side_effect=[(reply, []) for reply in replies])
        retries = []
        with patch.object(orchestrator, "_sleep", new=AsyncMock()) as sleep:
            text, tool_calls = await orchestrator.call_with_retry(
                fn, max_retries=1, on_retry=lambda attempt, delay, error: retries.append(attempt))
        self.assertEqual(text, "ok")
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [2.0, 2.0, 4])
        self.assertEqual(retries, [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
