"""Form reading and filling on a portal page built like the Common App:
unlabeled questions, a type-to-search dropdown, hidden radios, word counters,
a length limit, and a cookie banner over the Continue button."""
import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import claude_tools
from tools import browser as bt

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "portal_form.html"


class PortalFormTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copy(FIXTURE, self.tmp / "portal.html")
        self._profile = bt.PROFILE_PATH
        bt.PROFILE_PATH = self.tmp / "profile.json"

    def tearDown(self):
        bt.PROFILE_PATH = self._profile

    def run_page(self, steps):
        async def go():
            key = "forms-test"
            try:
                nav = await bt.view(key, {"action": "navigate", "url": (self.tmp / "portal.html").as_uri()}, self.tmp)
                return nav["text"], await steps(key)
            finally:
                await bt.manager.close()  # each test has its own event loop: shut the browser fully
        try:
            return asyncio.run(go())
        except bt.BrowserError as exc:  # no Chromium here
            self.skipTest(str(exc))

    def test_reads_questions_and_fills_every_kind_with_read_back(self):
        async def steps(key):
            form = (await bt.view(key, {"action": "form"}, self.tmp))["text"]
            filled = (await bt.act(key, {"action": "fill_form", "fields": [
                {"field": "q1", "value": "fall 2027"}, {"field": "q2", "value": "Yes"},
                {"field": "q3", "value": "ghana"}, {"field": "q4", "value": "x" * 210},
                {"field": "q5", "value": " ".join(["word"] * 150)}, {"field": "q6", "value": True},
            ]}, self.tmp))["text"]
            return form, filled

        nav, (form, filled) = self.run_page(steps)
        self.assertIn("Cookie banner answered with 'reject all'", nav)
        for line in ["q1 [combobox] 'Preferred start term'",
                     "q2 [radio] 'Do you intend to pursue need-based financial aid?' = (empty) options: Yes | No",
                     "q3 [select] 'Country of citizenship'",
                     "q4 [text, max 200 chars]",
                     "q5 [textarea, 0/200 words] 'Tell us about a topic or idea that excites you.'",
                     "q6 [checkbox] 'I certify the information is accurate'"]:
            self.assertIn(line, form)
        self.assertIn("✓ q1 'Preferred start term' = 'Fall 2027'", filled)      # the listed choice, not the typed text
        self.assertIn("✓ q2 'Do you intend to pursue need-based financial aid?' = 'Yes'", filled)
        self.assertIn("✓ q3 'Country of citizenship' = 'Ghana'", filled)
        self.assertIn("too long: 210 characters, the field allows 200. Not filled", filled)  # refused, never cut off
        self.assertIn("(150/200 words)", filled)
        self.assertIn("✓ q6", filled)
        self.assertIn("No save request reached the site yet", filled)

    def test_unknown_choice_is_reported_not_guessed(self):
        async def steps(key):
            await bt.view(key, {"action": "form"}, self.tmp)
            return (await bt.act(key, {"action": "fill_form", "fields": [
                {"field": "q2", "value": "Maybe"}, {"field": "q3", "value": "Atlantis"}]}, self.tmp))["text"]

        _, filled = self.run_page(steps)
        self.assertIn("✗ q2", filled)
        self.assertIn("no option matches 'Maybe'", filled)
        self.assertIn("no option matches 'Atlantis'", filled)


class ClaudeRuntimeToolsTest(unittest.TestCase):
    def test_claude_runtime_gets_the_browser_without_hand_off(self):
        schemas = claude_tools._schemas()
        self.assertEqual(set(schemas), {"browser", "browser_action"})
        actions = schemas["browser"]["parameters"]["properties"]["action"]["enum"]
        self.assertNotIn("hand_off", actions)
        self.assertIn("show_window", actions)
        self.assertIn("form", actions)
        self.assertIn("fill_form", schemas["browser_action"]["parameters"]["properties"]["action"]["enum"])
        self.assertIn("Do not launch browsers", claude_tools.PROMPT)

    def test_real_sdk_hosts_the_tools_and_old_ones_still_start(self):
        try:
            import claude_agent_sdk as sdk
        except ImportError:
            self.skipTest("claude_agent_sdk not installed")

        async def emit(_event):
            pass

        self.assertIn(claude_tools.SERVER, claude_tools.servers(sdk, "c1", emit))
        self.assertTrue(claude_tools.prompt(sdk))
        old_sdk = type("OldSDK", (), {})()
        self.assertEqual(claude_tools.servers(old_sdk, "c1", emit), {})
        self.assertEqual(claude_tools.prompt(old_sdk), "")


if __name__ == "__main__":
    unittest.main()
