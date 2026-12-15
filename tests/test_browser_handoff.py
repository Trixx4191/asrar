"""Fixes from the Medium sign-up chat: a hidden browser is shown for a hand-off
instead of failing, read actions sent to browser_action still work, and a bad
skill name answers with the skill list."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")

from core import agent
from tools import browser


@unittest.skipUnless(browser.available()[0], "Playwright is not installed")
class BrowserHandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "index.html").write_text("<!doctype html><title>Join</title><h1>Sign up</h1>"
                                              "<input id=email aria-label=Email>")
        self.key = f"handoff-{id(self)}"
        self.manager = browser.BrowserManager()
        self.manager.headed = False
        self.manager.wants_headed = lambda: False

    def tearDown(self):
        asyncio.run(self.manager.close())
        self.tmp.cleanup()

    def test_snapshot_sent_to_browser_action_reads_the_page(self):
        async def run():
            original = browser.manager
            browser.manager = self.manager
            try:
                await browser.view(self.key, {"action": "navigate", "url": "index.html"}, self.root)
                return await browser.act(self.key, {"action": "snapshot"}, self.root)
            finally:
                browser.manager = original
        result = asyncio.run(run())
        self.assertIn("Sign up", result["text"])

    def test_show_reopens_a_hidden_browser_with_its_tabs_and_cookies(self):
        launched = []

        async def fake_launch(headed):
            # Stand-in for the visible window: headless, so the test opens nothing on screen.
            launched.append(headed)
            from playwright.async_api import async_playwright
            if self.manager._playwright is None:
                self.manager._playwright = await async_playwright().start()
            return await self.manager._playwright.chromium.launch(executable_path=browser.chromium_path(),
                                                                  headless=True)

        async def run():
            item, page = await self.manager.page(self.key)
            self.assertFalse(item.headed)
            await page.goto((self.root / "index.html").as_uri())
            await item.context.add_cookies([{"name": "cf", "value": "ok", "url": "https://example.com/"}])
            item.secrets.append("hunter2")
            self.manager._launch = fake_launch
            shown = await self.manager.show(self.key)
            cookies = await shown.context.cookies("https://example.com/")
            again = await self.manager.show(self.key)
            return item, shown, again, cookies

        old, shown, again, cookies = asyncio.run(run())
        self.assertEqual(launched, [True])
        self.assertTrue(shown.headed)
        self.assertIs(self.manager.sessions[self.key], shown)
        self.assertIs(again, shown)  # already visible: nothing reopened
        self.assertTrue(shown.page.url.endswith("index.html"))
        self.assertEqual([c["value"] for c in cookies if c["name"] == "cf"], ["ok"])
        self.assertEqual(shown.secrets, ["hunter2"])  # still scrubbed from output
        self.assertIsNotNone(self.manager._visible_browser)

    def test_show_without_a_browser_is_an_error(self):
        with self.assertRaises(browser.BrowserError):
            asyncio.run(self.manager.show("nobody"))


class SkillNameTest(unittest.TestCase):
    def test_unknown_skill_lists_the_skills(self):
        for name in ["list_skills", "", "no-such-skill-xyz"]:
            with self.subTest(name=name):
                result = asyncio.run(agent._dispatch_tool("use_skill", {"name": name}))
                self.assertNotIn("Call list_skills", result)
                self.assertTrue("Available skills" in result or "No skills are available" in result, result)


if __name__ == "__main__":
    unittest.main()
