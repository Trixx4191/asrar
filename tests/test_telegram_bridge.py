"""Telegram bridge: pairing, private-only access, turns, approvals, stop, steering, formatting and routes."""
import asyncio
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
os.environ["ASRAR_ROUTINES"] = "0"

import httpx

from core import approvals, memory, steering
from core import telegram_bridge as tg
from api.routes import chat as chat_routes

OWNER = {"id": 111, "first_name": "Sam", "username": "sam"}
STRANGER = {"id": 999, "first_name": "Eve"}


def message(sender, text="", chat_type="private", **extra):
    return {"message": {"message_id": 1, "chat": {"id": sender["id"], "type": chat_type}, "from": sender,
                        "text": text, **extra}}


class FakeBot:
    """Records Bot API calls; answers sendMessage with increasing message ids."""

    def __init__(self, fail_html=False):
        self.calls, self.next_id, self.fail_html = [], 100, fail_html

    async def call(self, method, http_timeout=30, **params):
        self.calls.append((method, params))
        if method == "sendMessage":
            if self.fail_html and params.get("parse_mode") == "HTML":
                raise tg.TelegramError(400, "Bad Request: can't parse entities")
            self.next_id += 1
            return {"message_id": self.next_id}
        return True

    async def upload(self, method, chat_id, field_name, path, caption=None):
        self.calls.append((method, {"chat_id": chat_id, "path": str(path)}))
        return {"message_id": 1}

    def texts(self):
        return [params.get("text", "") for method, params in self.calls if method == "sendMessage"]

    def methods(self):
        return [method for method, _ in self.calls]


def fake_turn(events):
    async def turn_events(req, conversation_id, workspace_path=None):
        fake_turn.calls.append({"message": req.message, "conversation_id": conversation_id,
                                "permission_mode": req.permission_mode, "runtime": req.runtime})
        yield {"conversation_id": conversation_id}
        for event in events:
            if callable(event):
                event = await event(conversation_id)
            if event is not None:
                yield event
    return turn_events


fake_turn.calls = []


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [
            patch.object(tg, "STATE_PATH", root / "telegram.json"),
            patch.object(memory, "DB_PATH", root / "test.db"),
            patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_ALLOWED_USERS": "",
                                    "TELEGRAM_PERMISSION_MODE": ""}),
        ]
        for item in self.patches:
            item.start()
        memory.init_db()
        fake_turn.calls.clear()
        self.bridge = tg.TelegramBridge()
        self.bridge.bot_info = {"username": "AsrarTestBot", "first_name": "Asrār"}
        self.bot = FakeBot()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def pair_owner(self):
        tg._update(users={str(OWNER["id"]): {"name": "Sam", "username": "sam", "paired_at": "2026-12-23T10:00:00"}})

    async def settle(self):
        for run in list(self.bridge._runs.values()):
            if run.task:
                await asyncio.wait_for(asyncio.shield(run.task), 5)


class PairingTest(BridgeTestCase):
    def test_strangers_are_turned_away_once_and_never_reach_the_agent(self):
        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "hi"}])):
                await self.bridge._handle(self.bot, message(STRANGER, "rm -rf ~"))
                await self.bridge._handle(self.bot, message(STRANGER, "please"))
        asyncio.run(run())
        self.assertEqual(fake_turn.calls, [])
        self.assertEqual(len(self.bot.texts()), 1)  # warned once, then ignored
        self.assertIn("private Asrār bot", self.bot.texts()[0])

    def test_pairing_code_pairs_once_and_wrong_codes_burn_it(self):
        state = self.bridge.new_pairing()
        code = state["pairing"]["code"]
        self.assertEqual(len(code), 8)
        self.assertEqual(state["pairing"]["link"], f"https://t.me/AsrarTestBot?start={code}")

        async def run():
            await self.bridge._handle(self.bot, message(STRANGER, "/pair 00000000" if code != "00000000" else "/pair 1"))
            await self.bridge._handle(self.bot, message(OWNER, f"/start {code}"))  # the t.me deep link
        asyncio.run(run())
        self.assertFalse(tg.is_allowed(STRANGER["id"]))
        self.assertTrue(tg.is_allowed(OWNER["id"]))
        self.assertIsNone(tg._active_pairing())  # one use only
        self.assertEqual([user["id"] for user in tg.users()], [OWNER["id"]])

        code = self.bridge.new_pairing()["pairing"]["code"]
        wrong = "1" + code[1:] if code[0] != "1" else "2" + code[1:]
        for _ in range(tg.PAIR_ATTEMPTS):
            self.assertFalse(tg.try_pair(STRANGER, wrong))
        self.assertFalse(tg.try_pair(STRANGER, code))  # burned after five wrong tries

    def test_expired_code_and_env_allowlist(self):
        tg._update(pair={"code": "12345678", "expires": time.time() - 1, "attempts": 0})
        self.assertFalse(tg.try_pair(OWNER, "12345678"))
        with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": "111, 222"}):
            self.assertTrue(tg.is_allowed(111))
            self.assertTrue(tg.is_allowed(222))
            self.assertFalse(tg.is_allowed(999))
            self.assertFalse(tg.is_allowed("111"))  # ids from Telegram are ints
            with self.assertRaises(ValueError):
                self.bridge.remove_user(222)

    def test_groups_are_left(self):
        self.pair_owner()

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "x"}])):
                await self.bridge._handle(self.bot, message(OWNER, "hello", chat_type="group"))
        asyncio.run(run())
        self.assertEqual(self.bot.methods(), ["leaveChat"])
        self.assertEqual(fake_turn.calls, [])


class TurnTest(BridgeTestCase):
    def test_message_runs_a_turn_in_one_conversation_per_chat(self):
        self.pair_owner()
        events = [{"tool_start": "run_command", "args": {"command": "ls"}},
                  {"token": "partial"}, {"done": True, "response": "Here is **the** answer."}]

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn(events)):
                await self.bridge._handle(self.bot, message(OWNER, "list my files"))
                await self.settle()
                await self.bridge._handle(self.bot, message(OWNER, "and again"))
                await self.settle()
                await self.bridge._handle(self.bot, message(OWNER, "/new"))
                await self.bridge._handle(self.bot, message(OWNER, "fresh start"))
                await self.settle()
        asyncio.run(run())
        first, second, third = fake_turn.calls
        self.assertEqual(first["message"], "list my files")
        self.assertEqual(first["permission_mode"], "workspace-write")  # not the desktop's full access
        self.assertEqual(first["runtime"], "api")
        self.assertEqual(first["conversation_id"], second["conversation_id"])
        self.assertNotEqual(second["conversation_id"], third["conversation_id"])
        self.assertTrue(memory.get_conversation(first["conversation_id"])["title"].startswith("Telegram · list my files"))
        self.assertIn("Here is <b>the</b> answer.", self.bot.texts())
        self.assertIn("deleteMessage", self.bot.methods())  # the "Working…" note is removed

    def test_html_rejected_falls_back_to_plain_text_and_errors_are_reported(self):
        self.pair_owner()
        self.bot = FakeBot(fail_html=True)

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "a <b> c"},
                                                                     {"error": "model unavailable"}])):
                await self.bridge._handle(self.bot, message(OWNER, "go"))
                await self.settle()
        asyncio.run(run())
        self.assertIn("a <b> c", self.bot.texts())
        self.assertTrue(any(text.startswith("⚠️ model unavailable") for text in self.bot.texts()))

    def test_approval_buttons_answer_the_pending_question(self):
        self.pair_owner()
        state = {}

        async def ask(conversation_id):
            action_id, future = approvals.request(conversation_id, "run_command")
            state["action"] = action_id
            state["future"] = future
            return approvals.question_event(action_id, "run_command", "Outside the workspace", '{"command": "sudo x"}')

        async def wait_for_answer(conversation_id):
            state["answer"] = await state["future"]
            approvals.discard(state["action"])
            return {"approval_resolved": True, "action_id": state["action"], "decision": state["answer"]}

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([ask, wait_for_answer, {"done": True, "response": "ran it"}])):
                await self.bridge._handle(self.bot, message(OWNER, "do the thing"))
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if self.bridge._runs.get(OWNER["id"]) and self.bridge._runs[OWNER["id"]].questions:
                        break
                question = next(params for method, params in self.bot.calls
                                if method == "sendMessage" and params.get("reply_markup"))
                buttons = question["reply_markup"]["inline_keyboard"]
                self.assertEqual([b["text"] for row in buttons for b in row], ["Allow once", "Allow for this chat", "Deny"])
                # Someone else pressing the button changes nothing.
                await self.bridge._on_button(self.bot, {"id": "q0", "from": STRANGER, "data": buttons[0][0]["callback_data"],
                                                        "message": {"message_id": 5, "chat": {"id": OWNER["id"]}}})
                self.assertFalse(state["future"].done())
                await self.bridge._on_button(self.bot, {"id": "q1", "from": OWNER, "data": buttons[0][1]["callback_data"],
                                                        "message": {"message_id": 5, "chat": {"id": OWNER["id"]}}})
                await self.settle()
        asyncio.run(run())
        self.assertEqual(state["answer"], "allow_chat")
        self.assertIn("ran it", self.bot.texts())
        edits = [params for method, params in self.bot.calls if method == "editMessageReplyMarkup"]
        self.assertTrue(any("Allowed for this chat" in str(params) for params in edits))

    def test_detail_forms_are_never_answered_over_telegram(self):
        self.pair_owner()

        async def form(conversation_id):
            action_id, _ = approvals.request(conversation_id, "request_details", raw=True)
            event = approvals.input_event(action_id, "request_details", "Sign in to the shop",
                                          [{"id": "password", "label": "Password", "secret": True}])
            approvals.discard(action_id)
            return event

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([form, {"done": True, "response": "ok"}])):
                await self.bridge._handle(self.bot, message(OWNER, "buy it"))
                await self.settle()
        asyncio.run(run())
        note = next(text for text in self.bot.texts() if "needs some details" in text)
        self.assertIn("answer this in the Asrār app", note)
        self.assertFalse(any(params.get("reply_markup") for method, params in self.bot.calls if method == "sendMessage"))

    def test_stop_cancels_and_busy_messages_steer(self):
        self.pair_owner()

        async def slow(conversation_id):
            steering.begin(conversation_id)
            try:
                await asyncio.sleep(30)
            finally:
                steering.end(conversation_id)

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([slow])):
                await self.bridge._handle(self.bot, message(OWNER, "long job"))
                await asyncio.sleep(0.05)
                await self.bridge._handle(self.bot, message(OWNER, "also check the logs"))
                await self.bridge._handle(self.bot, message(OWNER, "/status"))
                run_ = self.bridge._runs[OWNER["id"]]
                await self.bridge._handle(self.bot, message(OWNER, "/stop"))
                with self.assertRaises(asyncio.CancelledError):
                    await run_.task
                await asyncio.sleep(0)
        asyncio.run(run())
        texts = self.bot.texts()
        self.assertIn("Added to the task Asrār is working on.", texts)
        self.assertTrue(any(text.startswith("Working for") for text in texts))
        self.assertIn("⏹ Stopped.", texts)
        self.assertEqual(self.bridge._runs, {})
        self.assertEqual(len(fake_turn.calls), 1)

    def test_files_are_listed_like_desktop_uploads(self):
        self.pair_owner()

        async def download(file_id, destination):
            destination.write_bytes(b"data")
            return destination
        self.bot.download = download

        async def run():
            with patch("api.routes.uploads.UPLOADS_DIR", Path(self.tmp.name) / "uploads"), \
                 patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "seen"}])):
                await self.bridge._handle(self.bot, message(OWNER, "", caption="what is this?",
                                                            document={"file_id": "F1", "file_name": "../report.pdf", "file_size": 4}))
                await self.settle()
        asyncio.run(run())
        sent = fake_turn.calls[0]["message"]
        self.assertTrue(sent.startswith("what is this?\n\nAttached files:\n- "))
        self.assertTrue(sent.endswith("report.pdf"))
        self.assertNotIn("..", sent)

    def test_oversized_files_are_refused_before_downloading(self):
        self.pair_owner()

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "x"}])):
                await self.bridge._handle(self.bot, message(OWNER, "", document={"file_id": "F", "file_name": "big.iso",
                                                                                 "file_size": tg.MAX_DOWNLOAD + 1}))
        asyncio.run(run())
        self.assertEqual(fake_turn.calls, [])
        self.assertIn("over 20 MB", self.bot.texts()[0])


class FormattingTest(unittest.TestCase):
    def test_markdown_to_telegram_html(self):
        html = tg.to_html("# Plan\n**bold** *it* ~~old~~ `a<b` & [docs](https://x.io/?a=1&b=2)\n```py\nx = '**' < 2\n```")
        self.assertIn("<b>Plan</b>", html)
        self.assertIn("<b>bold</b> <i>it</i> <s>old</s> <code>a&lt;b</code> &amp;", html)
        self.assertIn('<a href="https://x.io/?a=1&amp;b=2">docs</a>', html)
        self.assertIn('<pre><code class="language-py">x = \'**\' &lt; 2</code></pre>', html)
        self.assertEqual(tg.to_html("- item * not italic"), "- item * not italic")
        self.assertNotIn("<a", tg.to_html("[x](javascript:alert(1))"))

    def test_long_replies_split_with_balanced_code_blocks(self):
        text = "Intro\n```\n" + "\n".join("x" * 80 for _ in range(120)) + "\n```\nOutro " + "y" * 9000
        parts = tg.split_markdown(text, 1000)
        self.assertTrue(all(len(part) <= 1000 for part in parts))
        self.assertTrue(all(part.count("```") % 2 == 0 for part in parts))
        self.assertEqual(tg.split_markdown("  "), [])

    def test_commands_and_steps(self):
        self.assertEqual(tg._command("/stop@AsrarTestBot", "AsrarTestBot"), ("stop", ""))
        self.assertEqual(tg._command("/stop@SomeoneElse", "AsrarTestBot"), (None, ""))
        self.assertEqual(tg._command("/PAIR  1234 ", None), ("pair", "1234"))
        self.assertEqual(tg.describe_step("run_command", {"command": "ls   -la"}), "run_command: ls -la")
        self.assertEqual(tg.describe_step("think", {}), "think")

    def test_token_is_redacted_from_http_logs(self):
        record = logging.LogRecord("httpx", logging.INFO, __file__, 1, 'HTTP Request: %s %s "%s"', (
            "POST", "https://api.telegram.org/bot123456:AAH-secret_part/getUpdates", "HTTP/1.1 200 OK"), None)
        for item in logging.getLogger("httpx").filters:
            item.filter(record)
        self.assertNotIn("secret_part", record.getMessage())
        self.assertIn("/bot<token>/getUpdates", record.getMessage())


class BotApiTest(BridgeTestCase):
    def test_errors_and_bad_token_stop_polling(self):
        def handler(request):
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})

        async def run():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with self.assertRaises(tg.TelegramError) as caught:
                await tg.Bot("1:x", client).call("getMe")
            self.assertEqual(caught.exception.code, 401)
            tg._update(token="123456:" + "A" * 35)
            self.bridge._client = client
            self.bridge.bot_info = None
            self.bridge._started = True
            await asyncio.wait_for(self.bridge._loop(), 5)  # returns instead of retrying forever
            await client.aclose()
        asyncio.run(run())
        self.assertEqual(self.bridge.state, "bad_token")

    def test_full_poll_loop_against_a_mock_telegram(self):
        """getMe → getUpdates → a paired user's message → a turn → the reply, through the real HTTP client."""
        self.pair_owner()
        sent, polls = [], []

        def handler(request):
            method = request.url.path.rsplit("/", 1)[-1]
            body = __import__("json").loads(request.content or b"{}")
            if method == "getMe":
                return httpx.Response(200, json={"ok": True, "result": {"id": 1, "username": "AsrarTestBot", "first_name": "Asrār"}})
            if method == "getUpdates":
                polls.append(body.get("offset"))
                updates = [{"update_id": 41, **message(OWNER, "what time is it?")}] if len(polls) == 1 else []
                return httpx.Response(200, json={"ok": True, "result": updates})
            if method == "sendMessage":
                sent.append(body)
                return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})
            return httpx.Response(200, json={"ok": True, "result": True})

        async def run():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            tg._update(token="123456:" + "A" * 35)
            self.bridge._client = client
            self.bridge.bot_info = None
            self.bridge._started = True
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "It's **noon**."}])):
                loop = asyncio.create_task(self.bridge._loop())
                for _ in range(200):
                    await asyncio.sleep(0.01)
                    if any("noon" in item.get("text", "") for item in sent):
                        break
                loop.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await loop
            await client.aclose()
        asyncio.run(run())
        self.assertEqual(polls[0], None)
        self.assertIn(42, polls)  # the next poll confirms update 41
        self.assertEqual(tg._load()["offset"], 42)  # saved, so a restart doesn't run it twice
        reply = next(item for item in sent if "noon" in item["text"])
        self.assertEqual(reply, {"chat_id": OWNER["id"], "text": "It's <b>noon</b>.", "parse_mode": "HTML",
                                 "link_preview_options": {"is_disabled": True}})
        self.assertEqual(fake_turn.calls[0]["message"], "what time is it?")
        self.assertEqual(self.bridge.state, "running")

    def test_network_errors_never_show_the_token(self):
        def handler(request):
            raise httpx.ConnectError(f"failed for {request.url}")

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(ConnectionError) as caught:
                    await tg.Bot("123456:SECRETSECRET", client).call("getMe")
            return str(caught.exception)
        self.assertNotIn("SECRETSECRET", asyncio.run(run()))


class RouteTest(BridgeTestCase):
    def test_routes(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api.routes import telegram as telegram_routes
        app = FastAPI()
        app.include_router(telegram_routes.router, prefix="/telegram")
        client = TestClient(app)
        headers = {"X-Asrar-Client": "desktop-v1"}
        self.assertEqual(client.get("/telegram").status_code, 403)  # the app only
        with patch.object(tg, "bridge", self.bridge), patch.object(telegram_routes, "bridge", self.bridge):
            status = client.get("/telegram", headers=headers).json()
            self.assertFalse(status["configured"])
            self.assertEqual(status["state"], "not_configured")
            self.assertEqual(client.post("/telegram/pair", headers=headers).status_code, 409)
            self.assertEqual(client.put("/telegram/token", headers=headers, json={"token": "nope"}).status_code, 422)

            async def get_me(self_, method, http_timeout=30, **params):
                return {"id": 1, "username": "AsrarTestBot", "first_name": "Asrār"}
            with patch.object(tg.Bot, "call", get_me):
                saved = client.put("/telegram/token", headers=headers, json={"token": "123456:" + "A" * 35}).json()
            self.assertEqual(saved["token_source"], "saved")
            self.assertNotIn("AAAAAAAA", str(saved))  # the token is never sent back
            pairing = client.post("/telegram/pair", headers=headers).json()["pairing"]
            self.assertEqual(len(pairing["code"]), 8)
            self.assertEqual(client.patch("/telegram", headers=headers, json={"permission_mode": "ask"}).json()["permission_mode"], "ask")
            self.assertEqual(client.patch("/telegram", headers=headers, json={"permission_mode": "root"}).status_code, 422)
            self.pair_owner()
            self.assertEqual(client.delete(f"/telegram/users/{OWNER['id']}", headers=headers).json()["users"], [])
            self.assertEqual(client.delete("/telegram/users/5", headers=headers).status_code, 404)
            cleared = client.put("/telegram/token", headers=headers, json={"token": ""}).json()
            self.assertFalse(cleared["configured"])


if __name__ == "__main__":
    unittest.main()
