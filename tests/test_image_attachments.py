"""Images attached in the desktop app reach vision models as image input, only
from Asrār's own upload folder, and are never written into saved history."""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from api.routes import uploads
from core import agent, attachments, orchestrator
from providers import anthropic, google, openai_compat
from providers.base import Message, ProviderResponse

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class ImageAttachmentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "uploads"
        (self.root / "abc").mkdir(parents=True)
        self.image = self.root / "abc" / "hero.png"
        self.image.write_bytes(PNG)
        (self.root / "abc" / "brief.txt").write_text("brief")
        self.outside = Path(self.tmp.name) / "secret.png"
        self.outside.write_bytes(PNG)
        patcher = mock.patch.object(uploads, "UPLOADS_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def message(self, *paths):
        return "Check the mockup.\n\nAttached files:\n" + "\n".join(f"- {path}" for path in paths)

    def test_only_uploaded_images_are_picked(self):
        text = self.message(self.image, self.root / "abc" / "brief.txt", self.outside, self.root / "abc" / ".." / ".." / "secret.png")
        self.assertEqual(attachments.image_paths(text), [str(self.image.resolve())])
        self.assertEqual(attachments.image_paths("No files here."), [])

    def test_vision_detection(self):
        self.assertTrue(attachments.sees_images({"id": "gpt-4.1"}))
        self.assertTrue(attachments.sees_images({"id": "gemini-3.8-flash"}))
        self.assertTrue(attachments.sees_images({"id": "anything", "strengths": ["multimodal"]}))
        self.assertFalse(attachments.sees_images({"id": "deepseek-chat"}))
        # OpenRouter flags every model as vision; a text-only one must not get images.
        self.assertFalse(attachments.sees_images({"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "provider": "openrouter"}))
        self.assertFalse(attachments.sees_images({"id": "gpt-4.1", "vision": False}))

    def test_provider_formats(self):
        content = attachments.user_content("Look", [str(self.image)])
        self.assertEqual(content[-1], {"type": "text", "text": "Look"})
        claude = anthropic.to_messages([Message(role="user", content=content)])
        self.assertEqual(claude[0]["content"][0]["source"]["media_type"], "image/png")
        self.assertEqual(claude[0]["content"][0]["type"], "image")
        parts = openai_compat._content(content)
        self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(parts[1], {"type": "text", "text": "Look"})
        self.assertEqual(attachments.to_google_parts(content)[0]["inline_data"]["mime_type"], "image/png")
        self.assertEqual(openai_compat._content("plain"), "plain")

    def test_images_ride_on_the_turn_but_are_not_saved(self):
        turn = [{"role": "user", "content": "date\n\nCheck", "images": [str(self.image)]},
                {"role": "assistant", "content": "Looks good."}]
        provider_messages = agent._provider_messages(turn)
        self.assertIsInstance(provider_messages[0].content, list)
        saved = agent._turn_for_save(turn, 0, "Check")
        self.assertNotIn("images", saved[0])
        self.assertEqual(saved[0]["content"], "Check")

    def test_upload_names_cannot_escape(self):
        self.assertEqual(uploads.safe_name("../../etc/passwd"), "passwd")
        self.assertEqual(uploads.safe_name(".env"), "env")
        self.assertEqual(uploads.safe_name(""), "file")


class AgentImageTurnTest(unittest.IsolatedAsyncioTestCase):
    """The agent loop with fake providers: what each model is actually sent."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "u1").mkdir()
        self.image = root / "u1" / "mockup.png"
        self.image.write_bytes(PNG)
        patcher = mock.patch.object(uploads, "UPLOADS_DIR", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent = {}

    def provider(self, key):
        response = ProviderResponse("Seen.", key, "test")

        async def stream_complete(**kwargs):
            self.sent[key] = kwargs["messages"]
            yield {"type": "token", "text": "Seen."}
            yield {"type": "done", "response": response}

        async def complete(**kwargs):
            self.sent[key] = kwargs["messages"]
            return response
        return SimpleNamespace(is_available=lambda: True, stream_complete=stream_complete, complete=complete)

    async def run_turn(self, models, selected, force_model=None):
        decision = SimpleNamespace(selected_model_key=selected, selected_model=models[selected],
                                   fallback_chain=[key for key in models if key != selected], reason="test", task_type="general")
        providers = {key: self.provider(key) for key in models}
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(agent, "route_async", AsyncMock(return_value=decision)))
            stack.enter_context(mock.patch.object(agent, "load_registry", return_value={"models": models}))
            stack.enter_context(mock.patch.object(agent, "get_provider", side_effect=lambda name, model=None: providers[model["key"]]))
            stack.enter_context(mock.patch.object(agent, "_log"))
            stack.enter_context(mock.patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])))
            stack.enter_context(mock.patch.object(orchestrator, "is_available", return_value=True))
            stack.enter_context(mock.patch.object(orchestrator, "record_success"))
            text = f"What does this mockup say?\n\nAttached files:\n- {self.image}"
            return [event async for event in agent.run_task_stream(text, force_model=force_model)]

    @staticmethod
    def model(key, model_id):
        return {"key": key, "id": model_id, "provider": "test", "display_name": key}

    def last_user(self, key):
        return [m for m in self.sent[key] if m.role == "user"][-1].content

    async def test_vision_model_is_tried_first_and_gets_the_image(self):
        models = {"text": self.model("text", "deepseek-chat"), "eyes": self.model("eyes", "gpt-4.1")}
        await self.run_turn(models, "text")
        self.assertIn("eyes", self.sent)
        self.assertNotIn("text", self.sent)
        content = self.last_user("eyes")
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(base64.b64decode(content[0]["data"]), PNG)

    async def test_a_chosen_model_without_vision_is_told_it_cannot_see(self):
        models = {"text": self.model("text", "deepseek-chat")}
        await self.run_turn(models, "text", force_model="text")
        content = self.last_user("text")
        self.assertIsInstance(content, str)
        self.assertIn("were not shown to you", content)


if __name__ == "__main__":
    unittest.main()
