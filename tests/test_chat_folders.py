"""Each chat keeps its own folder, and can be moved to another one from the chat."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from core import codex_chat, memory, preferences, steering, workspace
from api.routes import chat, conversations


class ChatFolderTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.default, self.project, self.other = (self.root / name for name in ("default", "project", "other"))
        for folder in (self.default, self.project, self.other):
            folder.mkdir()
        self.patches = [patch.object(memory, "DB_PATH", self.root / "test.db"),
                        patch.object(preferences, "PREFERENCES_PATH", self.root / "preferences.json")]
        for p in self.patches:
            p.start()
        memory.init_db()
        preferences.save_preferences({"workspace": str(self.default)})
        self.conv = memory.create_conversation("Folder test")
        app = FastAPI()
        app.include_router(chat.router, prefix="/chat")
        app.include_router(conversations.router, prefix="/conversations")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    async def turn(self):
        """Send one API-engine message; returns the folder the turn ran in."""
        seen = {}

        async def stream(**kwargs):
            seen["workspace"] = str(workspace.current())
            seen["options"] = kwargs["options"].workspace
            yield {"done": True, "response": "ok", "tool_calls": [], "model_used": "test"}

        with patch.object(chat, "run_task_stream", new=stream):
            response = await self.client.post("/chat/stream", json={"message": "hello", "conversation_id": self.conv})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen["workspace"], seen["options"])
        return seen["workspace"]

    async def test_chat_keeps_the_folder_it_started_in(self):
        self.assertEqual(await self.turn(), str(self.default))
        preferences.save_preferences({"workspace": str(self.other)})
        self.assertEqual(await self.turn(), str(self.default))
        new = memory.create_conversation("New chat")
        self.conv = new
        self.assertEqual(await self.turn(), str(self.other))

    async def test_moving_a_chat_changes_where_it_works(self):
        await self.turn()
        response = await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.project)})
        self.assertEqual(response.json(), {"workspace": str(self.project)})
        self.assertEqual(await self.turn(), str(self.project))
        detail = (await self.client.get(f"/conversations/{self.conv}")).json()["conversation"]
        self.assertEqual(detail["workspace"], str(self.project))

    async def test_chat_list_names_each_chats_folder(self):
        memory.set_chat_folder(self.conv, str(self.project))
        gone = memory.create_conversation("Folder since deleted")
        memory.set_chat_folder(gone, str(self.root / "gone"))
        plain = memory.create_conversation("Default folder")
        listed = {item["id"]: item for item in (await self.client.get("/conversations")).json()["conversations"]}
        self.assertEqual(listed[self.conv]["workspace"], str(self.project))
        self.assertIsNone(listed[gone]["workspace"])
        self.assertIsNone(listed[plain]["workspace"])
        self.assertNotIn("own", listed[plain])

    async def test_move_is_refused_for_missing_folders_unknown_chats_and_running_tasks(self):
        missing = await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.root / "gone")})
        self.assertEqual(missing.status_code, 400)
        blank = await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": "  "})
        self.assertEqual(blank.status_code, 400)
        unknown = await self.client.put("/conversations/nope/workspace", json={"workspace": str(self.project)})
        self.assertEqual(unknown.status_code, 404)
        steering.begin(self.conv)
        try:
            busy = await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.project)})
        finally:
            steering.end(self.conv)
        self.assertEqual(busy.status_code, 409)
        self.assertIsNone(memory.get_chat_folder(self.conv))

    async def test_moving_an_account_chat_starts_a_new_session_there(self):
        codex_chat.save_session(self.conv, "thread-1", str(self.default), "scope", runtime="claude")
        self.assertEqual(memory.get_chat_folder(self.conv), str(self.default))
        await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.project)})
        session = codex_chat.session_for(self.conv)
        self.assertEqual((session["runtime"], session["thread_id"], session["workspace"]), ("claude", None, str(self.project)))
        settings, resume = codex_chat.chat_folder(session, preferences.load_preferences())
        self.assertEqual(settings.workspace, str(self.project))
        self.assertFalse(resume)
        # Same folder again: the session is left alone.
        codex_chat.save_session(self.conv, "thread-2", str(self.project), "scope", runtime="claude")
        await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.project)})
        self.assertEqual(codex_chat.session_for(self.conv)["thread_id"], "thread-2")

    async def test_recent_folders_are_newest_first_without_duplicates_or_missing_ones(self):
        gone = self.root / "gone"
        gone.mkdir()
        chats = [memory.create_conversation(name) for name in ("a", "b", "c", "d")]
        for conversation, folder in zip(chats, (self.project, self.other, gone, self.project)):
            memory.set_chat_folder(conversation, str(folder))
            memory.add_message(conversation, "user", "hi")  # moves the chat up the list
        gone.rmdir()
        response = (await self.client.get("/conversations/folders")).json()
        self.assertEqual(response, {"default": str(self.default), "folders": [str(self.project), str(self.other)]})

    async def test_a_folder_stays_in_the_menu_after_its_last_chat_moves_away(self):
        await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.project)})
        await self.client.put(f"/conversations/{self.conv}/workspace", json={"workspace": str(self.other)})
        folders = (await self.client.get("/conversations/folders")).json()["folders"]
        self.assertEqual(folders, [str(self.other), str(self.project)])

    async def test_a_missing_chat_folder_falls_back_to_the_default(self):
        gone = self.root / "gone"
        gone.mkdir()
        memory.set_chat_folder(self.conv, str(gone))
        gone.rmdir()
        self.assertIsNone(memory.get_chat_folder(self.conv))
        self.assertEqual(await self.turn(), str(self.default))
        self.assertEqual(memory.get_chat_folder(self.conv), str(self.default))


if __name__ == "__main__":
    unittest.main()
