import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from core import preferences, skills, writing_style

WRITING = [
    "Write an email to our customers announcing the new pricing",
    "Draft a LinkedIn post about our product launch",
    "can you write landing page copy for our website",
    "Please write marketing copy for the spring sale",
    "Polish this:\nWe are thrilled to unveil our seamless new app.",
    "Make this sound less robotic: Our platform empowers teams.",
    "Humanize this paragraph",
    "write a press release for the funding round",
    "Write the API docs for the billing service",
    "help me write a cover letter",
    "I need a tagline for a coffee brand",
    "draft a reply to this customer complaint",
    "Write a video script for our product demo",
    "Write an email about the new function we shipped",
    "compose a thank-you note to the team",
]

NOT_WRITING = [
    "Write a python script that emails me daily",
    "write a function that sends an email",
    "fix the bug in agent.py",
    "Write unit tests for the classifier",
    "refactor the login component",
    "create a react component for the landing page",
    "write a commit message for these changes",
    "Rewrite this:\n```python\ndef f(): pass\n```",
    "write a regex to match emails",
    "build a website for my bakery",
    "create a new post endpoint",
    "add an email field to the signup form",
    "make a report of disk usage",
    "hi",
    "thanks!",
    "what is the capital of France",
    "explain how async works",
    "summarize this file",
    "",
]


class HumanizerSkillTest(unittest.TestCase):
    def test_skill_is_listed_and_loads(self):
        names = {skill["name"] for skill in skills.list_skills()}
        self.assertIn("humanizer", names)
        skill = skills.load_skill("humanizer")
        self.assertIsNotNone(skill)
        self.assertEqual(skill["path"], str(Path("skills") / "humanizer" / "SKILL.md"))
        self.assertIn("# Humanizer", skill["content"])
        self.assertIn("marketing copy", skill["description"])

    def test_skill_keeps_upstream_patterns_and_adds_section_g(self):
        content = skills.load_skill("humanizer")["content"]
        numbers = [int(n) for n in __import__("re").findall(r"(?m)^### ([0-9]+)\. ", content)]
        self.assertEqual(numbers, list(range(1, 33)))
        self.assertIn("## G. Additions in Asrār's copy", content)
        self.assertIn("Never invent quotations", content)

    def test_license_and_credit_ship_with_the_skill(self):
        folder = ROOT / "skills" / "humanizer"
        self.assertIn("Copyright (c) 2025 Siqi Chen", (folder / "LICENSE").read_text(encoding="utf-8"))
        credit = (folder / "UPSTREAM.md").read_text(encoding="utf-8")
        self.assertIn("https://github.com/blader/humanizer", credit)
        self.assertIn("a7d8ee075f06e624024beac0d4485b179a5e16ab", credit)

    def test_skill_tool_text_loads_it(self):
        skill, text = skills.skill_tool_text("humanizer")
        self.assertEqual(skill["name"], "humanizer")
        self.assertIn("## A. Staging instead of stating", text)


class WritingDetectionTest(unittest.TestCase):
    def test_writing_requests_trigger(self):
        for text in WRITING:
            with self.subTest(text=text):
                self.assertTrue(writing_style.is_writing_request(text))

    def test_coding_and_chat_requests_do_not(self):
        for text in NOT_WRITING:
            with self.subTest(text=text):
                self.assertFalse(writing_style.is_writing_request(text))

    def test_non_text_input_is_ignored(self):
        self.assertFalse(writing_style.is_writing_request(None))


class PreferenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(preferences, "PREFERENCES_PATH", Path(self.tmp.name) / "preferences.json")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_on_by_default(self):
        self.assertTrue(preferences.load_preferences().humanize_writing)
        self.assertTrue(writing_style.enabled())

    def test_toggle_turns_auto_skill_off_and_on(self):
        text = WRITING[0]
        self.assertIsNotNone(writing_style.prompt_item(text))
        preferences.save_preferences({"humanize_writing": False})
        self.assertFalse(writing_style.enabled())
        self.assertIsNone(writing_style.prompt_item(text))
        self.assertEqual(writing_style.runtime_note(text, "conv-off"), "")
        preferences.save_preferences({"humanize_writing": True})
        self.assertIsNotNone(writing_style.prompt_item(text))

    def test_other_turns_never_read_preferences(self):
        with mock.patch.object(writing_style, "enabled", side_effect=AssertionError("read preferences")):
            for text in NOT_WRITING:
                self.assertIsNone(writing_style.prompt_item(text))
                self.assertEqual(writing_style.runtime_note(text, "conv"), "")


class PromptTest(unittest.TestCase):
    def setUp(self):
        self.enabled = mock.patch.object(writing_style, "enabled", return_value=True)
        self.enabled.start()

    def tearDown(self):
        self.enabled.stop()

    def _prompt(self, text, compact=False):
        from core import agent
        with mock.patch.object(agent.model_registry, "compact_provider", return_value=compact):
            return agent._candidate_system_prompt("provider", text, "")

    def test_writing_turn_gets_the_full_skill(self):
        prompt, loaded = self._prompt(WRITING[2])
        self.assertIn("Skill applied automatically for this turn: humanizer", prompt)
        self.assertIn("## A. Staging instead of stating", prompt)
        self.assertNotIn("license: MIT", prompt)  # front matter is stripped
        self.assertEqual(loaded, ["humanizer"])

    def test_coding_turn_prompt_is_unchanged(self):
        from core import agent
        prompt, loaded = self._prompt("fix the bug in agent.py")
        self.assertNotIn("Skill applied automatically", prompt)
        self.assertEqual(loaded, [])
        with mock.patch.object(agent.model_registry, "compact_provider", return_value=False), \
                mock.patch.object(writing_style, "prompt_item", return_value=None):
            baseline, _ = agent._candidate_system_prompt("provider", "fix the bug in agent.py", "")
        self.assertEqual(prompt, baseline)

    def test_compact_models_get_a_short_version(self):
        prompt, loaded = self._prompt(WRITING[0], compact=True)
        self.assertIn(writing_style.COMPACT, prompt)
        self.assertNotIn("## A. Staging instead of stating", prompt)
        self.assertEqual(loaded, ["humanizer"])

    def test_explicit_invocation_is_not_duplicated(self):
        from core import agent
        expanded = [{"name": "humanizer", "content": "explicit body"}]
        with mock.patch.object(agent.model_registry, "compact_provider", return_value=False):
            prompt, loaded = agent._candidate_system_prompt("provider", "$humanizer " + WRITING[0], "", expanded)
        self.assertNotIn("Skill applied automatically", prompt)
        self.assertEqual(loaded, ["humanizer"])

    def test_runtime_note_sends_the_guide_once_per_conversation(self):
        first = writing_style.runtime_note(WRITING[1], "conv-runtime")
        self.assertIn('<asrar-skill name="humanizer">', first)
        self.assertIn("## A. Staging instead of stating", first)
        second = writing_style.runtime_note(WRITING[0], "conv-runtime")
        self.assertIn("humanizer skill given earlier", second)
        self.assertNotIn("## A.", second)
        self.assertEqual(writing_style.runtime_note("fix the bug in agent.py", "conv-runtime"), "")


if __name__ == "__main__":
    unittest.main()
