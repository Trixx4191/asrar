"""Unfinished work is checkpointed and the turn's status is recorded, so a task
can be resumed after a crash, a quit, or a hit limit.

- A clean finish marks the turn "complete" (nothing to resume).
- Hitting the tool-round cap marks it "incomplete_soft" (safe to auto-continue).
- Failing after a tool ran marks it "incomplete_failure" AND leaves the work on
  disk (the whole point: reopening can continue instead of starting over).
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from core import agent, memory, orchestrator  # noqa: E402


class DummyProvider:
    """No stream_complete, so the agent takes the non-streaming call path."""
    def is_available(self):
        return True


def run_turn(fake_llm, *, rounds="100", conversation_id, user_message_id):
    model = {"id": "m", "provider": "m", "display_name": "Test Model"}
    decision = SimpleNamespace(selected_model_key="m", selected_model=model, fallback_chain=[],
                              reason="local test", task_type="general")
    orchestrator.reset_circuit("m")
    with patch.dict(os.environ, {"ASRAR_MAX_TOOL_ROUNDS": rounds, "ASRAR_MAX_TURN_RESUMES": "0"}), \
         patch.object(agent, "_route", AsyncMock(return_value=decision)), \
         patch.object(agent, "load_registry", return_value={"models": {"m": model}}), \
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
            opts = agent.TaskOptions(user_message_id=user_message_id)
            return [e async for e in agent.run_task_stream(
                "map this folder", history=memory.get_history(conversation_id),
                conversation_id=conversation_id, options=opts)]
        return asyncio.run(collect())


class TurnPersistenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_db = memory.DB_PATH
        memory.DB_PATH = Path(self._tmp.name) / "test.db"
        memory.init_db()
        self.cid = memory.create_conversation("t")

    def tearDown(self):
        memory.DB_PATH = self._prev_db
        self._tmp.cleanup()

    def _umid(self):
        return memory.add_message(self.cid, "user", "map this folder")

    def test_clean_finish_is_complete_with_nothing_to_resume(self):
        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            return "All mapped.", []

        run_turn(fake, conversation_id=self.cid, user_message_id=self._umid())
        self.assertEqual(memory.get_turn_status(self.cid)["status"], "complete")
        self.assertIsNone(memory.get_resumable(self.cid))

    def test_round_cap_is_soft_and_checkpoints_the_work(self):
        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            return "", [{"id": "c1", "name": "list_dir", "args": {"path": "."}}]  # never stops on its own

        run_turn(fake, rounds="1", conversation_id=self.cid, user_message_id=self._umid())
        resumable = memory.get_resumable(self.cid)
        self.assertIsNotNone(resumable)
        self.assertTrue(resumable["soft"])  # safe to auto-continue
        # The tool call and its result were checkpointed, not lost.
        history = memory.get_history(self.cid)
        self.assertTrue(any(m.get("role") == "tool" for m in history))

    def test_failure_after_a_tool_is_resumable_and_keeps_the_work(self):
        calls = {"n": 0}

        async def fake(provider, model_id, messages, system, provider_name, tool_choice=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return "", [{"id": "c1", "name": "list_dir", "args": {"path": "."}}]
            return "Provider error: HTTP 400 bad request", []  # not retryable — the turn fails

        run_turn(fake, conversation_id=self.cid, user_message_id=self._umid())
        resumable = memory.get_resumable(self.cid)
        self.assertIsNotNone(resumable)
        self.assertFalse(resumable["soft"])  # a failure waits for the user's say-so
        self.assertEqual(resumable["status"], "incomplete_failure")
        self.assertEqual(resumable["model_key"], "m")  # resume re-uses the model that did the work
        history = memory.get_history(self.cid)
        self.assertTrue(any(m.get("role") == "tool" for m in history))  # work preserved

    def test_all_circuits_open_fails_cleanly_without_crashing(self):
        """Regression: when every candidate short-circuits (all provider circuits
        open from repeated 503s) before a turn is built, the all-models-failed path
        must not trip over the unbound `messages` (it used to raise UnboundLocalError)."""
        umid = self._umid()
        model = {"id": "m", "provider": "m", "display_name": "Test Model"}
        decision = SimpleNamespace(selected_model_key="m", selected_model=model, fallback_chain=[],
                                  reason="local test", task_type="general")
        orchestrator.reset_circuit("m")

        async def fake(*a, **k):  # should never be reached — all candidates are skipped
            raise AssertionError("no model should have run")

        with patch.dict(os.environ, {"ASRAR_MAX_TURN_RESUMES": "0"}), \
             patch.object(agent, "_route", AsyncMock(return_value=decision)), \
             patch.object(agent, "load_registry", return_value={"models": {"m": model}}), \
             patch.object(agent, "get_provider", return_value=DummyProvider()), \
             patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])), \
             patch.object(agent, "_log"), \
             patch.object(orchestrator, "is_available", return_value=False), \
             patch.object(agent, "_llm_call_with_tools", new=fake):
            async def collect():
                opts = agent.TaskOptions(user_message_id=umid)
                return [e async for e in agent.run_task_stream(
                    "map this folder", history=memory.get_history(self.cid),
                    conversation_id=self.cid, options=opts)]
            events = asyncio.run(collect())

        # The turn fails cleanly with an error event (no exception bubbled up).
        self.assertTrue(any("error" in e for e in events))
        # Marked resumable so the user can retry once a provider recovers.
        self.assertEqual(memory.get_turn_status(self.cid)["status"], "incomplete_failure")
        # No phantom work saved, and the user's own message is still there.
        self.assertFalse(any(m.get("role") == "tool" for m in memory.get_history(self.cid)))


if __name__ == "__main__":
    unittest.main()
