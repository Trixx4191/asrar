"""The resume API: an unfinished turn is advertised on conversation load and the
/resume endpoint continues it (tagging the stand-in user row), while a finished
conversation has nothing to resume.
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from fastapi import HTTPException  # noqa: E402
from core import memory  # noqa: E402
from api.routes import conversations as conv_route  # noqa: E402
from api.routes import chat as chat_route  # noqa: E402


class ResumeApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._prev = memory.DB_PATH
        memory.DB_PATH = Path(self._tmp.name) / "test.db"
        memory.init_db()
        self.cid = memory.create_conversation("t")
        self.umid = memory.add_message(self.cid, "user", "do the thing")

    def tearDown(self):
        memory.DB_PATH = self._prev
        self._tmp.cleanup()

    def test_conversation_load_advertises_a_resumable_turn(self):
        memory.set_turn_status(self.cid, self.umid, "incomplete_failure", "boom")
        result = asyncio.run(conv_route.get_conversation(self.cid))
        resumable = result["conversation"]["resumable"]
        self.assertIsNotNone(resumable)
        self.assertEqual(resumable["status"], "incomplete_failure")
        self.assertFalse(resumable["soft"])

    def test_finished_conversation_has_nothing_to_resume(self):
        memory.set_turn_status(self.cid, self.umid, "complete")
        result = asyncio.run(conv_route.get_conversation(self.cid))
        self.assertIsNone(result["conversation"]["resumable"])

    def test_resume_endpoint_refuses_when_nothing_to_resume(self):
        memory.set_turn_status(self.cid, self.umid, "complete")
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(chat_route.resume_chat(self.cid))
        self.assertEqual(caught.exception.status_code, 409)

    def test_resume_continues_the_task_with_a_tagged_marker(self):
        memory.set_turn_status(self.cid, self.umid, "incomplete_soft", "ran out of room",
                               model_key="openrouter-openrouter-free")
        seen = {}

        async def fake_stream(**kwargs):
            # The resume turn runs; the nudge is the user input, history carries the work,
            # and it is pinned to the model the interrupted turn was using.
            assert "left off" in kwargs["user_input"].lower()
            seen["force_model"] = kwargs.get("force_model")
            yield {"done": True, "response": "Finished it.", "tool_calls": [], "model_used": "m", "task_type": "general"}

        async def run():
            with patch.object(chat_route, "run_task_stream", new=fake_stream):
                response = await chat_route.resume_chat(self.cid)
                return [chunk async for chunk in response.body_iterator]

        chunks = asyncio.run(run())
        self.assertTrue(any('"done": true' in c for c in chunks))
        self.assertTrue(any("Finished it." in c for c in chunks))
        self.assertEqual(seen["force_model"], "openrouter-openrouter-free")  # pinned to the turn's model
        # The stand-in user row is tagged resume, so the UI shows a divider not a bubble.
        rows = memory.get_messages_full(self.cid)
        resume_rows = [r for r in rows if r.get("task_type") == memory.RESUME_TASK_TYPE]
        self.assertEqual(len(resume_rows), 1)


if __name__ == "__main__":
    unittest.main()
