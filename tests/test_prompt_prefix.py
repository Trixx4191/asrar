"""The hosted prompt prefix stays lean and cacheable.

Two levers keep paid turns cheap and fast:
- default tool menus carry only first-reach tools; the rest are one discover_tools away;
- the system prompt is byte-stable turn to turn (the daily date rides the user message,
  not the cached system block), so providers reuse the cached [system][tools] prefix.
"""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import agent
from core.tool_catalog import ToolCatalog, PROFILES, GROUPS


class DefaultToolMenuTest(unittest.TestCase):
    def test_general_and_coding_drop_heavy_tools_but_keep_them_discoverable(self):
        heavy = GROUPS["browser"] | GROUPS["agents"] | GROUPS["automation"]
        for profile in ("general", "coding"):
            cat = ToolCatalog(agent.TOOL_SCHEMAS)
            cat.configure(profile, reset=True)
            names = {s["function"]["name"] for s in cat.schemas}
            self.assertEqual(names & heavy, set(), f"{profile} should not preload heavy tools")
            self.assertIn("read_file", names)   # first-reach tools stay
            self.assertIn("run_command", names)
            self.assertIn("discover_tools", names)
            # ...and a discover call brings the heavy ones back when a task needs them.
            cat.discover("browser")
            cat.discover("agents")
            after = {s["function"]["name"] for s in cat.schemas}
            self.assertTrue(heavy - GROUPS["automation"] <= after)

    def test_the_default_menu_is_meaningfully_smaller(self):
        cat = ToolCatalog(agent.TOOL_SCHEMAS)
        cat.configure("general", reset=True)
        # browser_action/manage_routine/spawn_agent alone are ~1,200 tokens of schema.
        self.assertLessEqual(len(cat.schemas), 18)


class StableSystemPrefixTest(unittest.TestCase):
    def test_date_is_not_in_the_system_environment_block(self):
        from types import SimpleNamespace
        from core.agent import _environment_prompt, TaskOptions
        env = _environment_prompt("workspace-write", TaskOptions(), True)
        self.assertNotIn("Date:", env)
        self.assertIn("Workspace:", env)  # the stable context stays, so it still caches

    def test_the_date_rides_a_per_turn_preamble_that_is_not_saved(self):
        preamble = agent._turn_preamble()
        self.assertIn("date", preamble.lower())
        messages = [
            {"role": "user", "content": preamble + "\n\nfix the bug"},
            {"role": "assistant", "content": "done"},
        ]
        saved = agent._turn_for_save(messages, 0, "fix the bug")
        self.assertEqual(saved[0]["content"], "fix the bug")  # clean user text, no date
        self.assertEqual(saved[1]["content"], "done")
        self.assertNotIn("date", saved[0]["content"].lower())


if __name__ == "__main__":
    unittest.main()
