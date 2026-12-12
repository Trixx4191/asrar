"""A reply cut off at the output-token ceiling is continued, not discarded.

A hosted model (e.g. the free OpenRouter router) can stop with finish_reason
"length" partway through an answer. The partial text has already streamed to the
user, so the agent asks the model to finish from where it stopped and stitches
the segments into one reply instead of failing the whole turn.
"""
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


class LengthProvider:
    """Streams scripted steps. A ("length", text) step stops at the output
    ceiling (finish_reason "length"); a plain string is a clean final answer."""

    capabilities = ProviderCapabilities()

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def is_available(self):
        return True

    async def stream_complete(self, **kwargs):
        self.requests.append(kwargs["messages"])
        step = self.steps.pop(0)
        truncated = isinstance(step, tuple) and step[0] == "length"
        resp = ProviderResponse(content=step[1] if truncated else step,
                                model_id="scripted", provider="groq")
        resp.finish_reason = "length" if truncated else "stop"
        yield {"type": "token", "text": resp.content}
        yield {"type": "done", "response": resp}


TALK = {
    "name": "talk",
    "prompt": "Explain something at length.",
    "files": {},
    "checks": [{"type": "response_contains", "any_of": ["aleph bet gimel"]}],
}


class TurnContinueTest(unittest.IsolatedAsyncioTestCase):
    async def run_task(self, provider, continues="4"):
        orchestrator.reset_circuit("groq")
        with patch.dict(os.environ, {"GROQ_API_KEY": "test", "ASRAR_MAX_LENGTH_CONTINUES": continues}), \
             patch.object(agent, "get_provider", return_value=provider), \
             patch.object(orchestrator, "_sleep", AsyncMock()):
            report = await runner.run_suite([TALK], "groq-code")
        return report["results"][0]

    async def test_truncated_reply_is_continued_and_stitched(self):
        provider = LengthProvider(("length", "ALEPH "), ("length", "BET "), "GIMEL.")
        result = await self.run_task(provider)

        self.assertEqual(result["response"], "ALEPH BET GIMEL.")  # one seamless reply
        self.assertFalse(result["incomplete"])
        self.assertEqual(len(provider.requests), 3)  # continued twice, then finished
        # The second request carries the continue instruction, as a user message.
        def role(m):
            return m.get("role") if isinstance(m, dict) else getattr(m, "role", None)

        def content(m):
            return m.get("content", "") if isinstance(m, dict) else getattr(m, "content", "")

        self.assertTrue(any("cut off" in str(content(m))
                            for m in provider.requests[1] if role(m) == "user"))
        self.assertTrue(any("continuing" in n.lower() for n in result["notices"]))

    async def test_budget_bounds_the_continuations_and_marks_incomplete(self):
        provider = LengthProvider(("length", "A"), ("length", "B"), ("length", "C"))
        result = await self.run_task(provider, continues="1")

        self.assertEqual(result["response"], "AB")  # one continuation allowed, then it stops
        self.assertTrue(result["incomplete"])  # honest: still truncated at the budget
        self.assertEqual(len(provider.requests), 2)


if __name__ == "__main__":
    unittest.main()
