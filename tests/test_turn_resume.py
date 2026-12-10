"""A dropped connection after tools have run resumes the turn instead of discarding the work.

A self-hosted model behind a tunnel (e.g. a Kaggle GPU) can drop the connection mid-run. The
tool results are already in the message history, so re-calling the model continues the turn
without repeating any side effect — the whole point of the turn-level resume.
"""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from pathlib import Path

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import agent, orchestrator


class DummyProvider:
    """No stream_complete, so the agent takes the non-streaming call path."""
    def is_available(self):
        return True


def run_with(fake_llm, resumes="5"):
    model = {"id": "remote-qwen", "provider": "remote-qwen", "display_name": "Qwen (Kaggle GPU)"}
    decision = SimpleNamespace(selected_model_key="remote-qwen", selected_model=model, fallback_chain=[],
                              reason="local test", task_type="general")
    orchestrator.reset_circuit("remote-qwen")
    with patch.dict(os.environ, {"ASRAR_MAX_TURN_RESUMES": resumes}), \
         patch.object(agent, "route_async", AsyncMock(return_value=decision)), \
         patch.object(agent, "load_registry", return_value={"models": {"remote-qwen": model}}), \
         patch.object(agent, "get_provider", return_value=DummyProvider()), \
         patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])), \
         patch.object(agent, "_log"), \
         patch.object(orchestrator, "is_available", return_value=True), \
         patch.object(orchestrator, "record_success"), \
         patch.object(orchestrator, "record_failure"), \
         patch.object(orchestrator, "retry_delay_seconds", return_value=0), \
         patch.object(agent, "_llm_call_with_tools", new=fake_llm), \
         patch.object(agent, "_call_tool", AsyncMock(return_value="alpha.py\nbeta.py")):
        async def collect():
            return [event async for event in agent.run_task_stream("map this folder")]
        return asyncio.run(collect())


class TurnResumeTest(unittest.TestCase):
    def test_dropped_connection_after_a_tool_resumes_and_finishes(self):
        calls = {"n": 0}

        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            calls["n"] += 1
            n = calls["n"]
            if n == 1:  # the model asks for a tool; it runs and its result enters the history
                return "", [{"id": "c1", "name": "list_dir", "args": {"path": "."}}]
            if n in (2, 3):  # the tunnel drops — orchestrator retries once, then hands the error up
                return "Provider error: ReadError", []
            return "Mapped the folder: alpha.py, beta.py.", []  # the resumed call continues the turn

        events = run_with(fake)
        done = next(e for e in events if e.get("done"))
        self.assertEqual(done["response"], "Mapped the folder: alpha.py, beta.py.")
        self.assertFalse(done.get("incomplete", False))
        self.assertEqual([t["tool"] for t in done["tool_calls"]], ["list_dir"])  # work preserved, not replayed
        self.assertNotIn("replay was stopped", done["response"])
        resume = next(e for e in events if "resume" in e)
        self.assertEqual(resume["resume"]["attempt"], 1)
        self.assertIn("Resuming where it left off", resume["notice"])

    def test_resume_budget_is_bounded_then_it_gives_up_honestly(self):
        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            if any(m.get("role") == "tool" for m in messages):  # after the tool ran, never recover
                return "Provider error: ReadError", []
            return "", [{"id": "c1", "name": "list_dir", "args": {"path": "."}}]

        events = run_with(fake, resumes="2")
        resumes = [e for e in events if "resume" in e]
        self.assertEqual([r["resume"]["attempt"] for r in resumes], [1, 2])  # stops at the budget
        failed = next(e for e in events if e.get("error"))  # no model left to take over
        self.assertIn("ReadError", failed["error"])  # honest about why it stopped

    def test_a_non_transient_error_is_not_resumed(self):
        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            if any(m.get("role") == "tool" for m in messages):
                return "Provider error: HTTP 400 bad request", []  # a bug, not a blip — resending won't help
            return "", [{"id": "c1", "name": "list_dir", "args": {"path": "."}}]

        events = run_with(fake)
        self.assertEqual([e for e in events if "resume" in e], [])  # a 400 is never resent
        self.assertTrue(any(e.get("error") for e in events))


if __name__ == "__main__":
    unittest.main()
