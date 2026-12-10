"""Asrar-Brain injects only a small, relevant, per-session-frozen slice of the vault."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import os

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import brain
from core.brain import config, notes, session


def note(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class BrainContextTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.vault = Path(self.temp.name) / "vault"
        self.work = Path(self.temp.name) / "work"
        (self.work / "alpha" / "src").mkdir(parents=True)
        (self.work / "beta").mkdir(parents=True)
        note(self.vault / "00 Home.md", "---\ntype: moc\n---\n# Home\n<!-- hidden hint -->\n- [[Alpha]] — active\n")
        note(self.vault / "05 People & Prefs" / "Working Preferences.md", "---\ntype: pref\n---\nUp: [[00 Home]]\n- be brief\n")
        note(self.vault / "01 Projects" / "Alpha" / "Alpha.md", f"---\npath: {self.work / 'alpha'}\n---\nUp: [[00 Home]]\nALPHA-MOC\n")
        note(self.vault / "01 Projects" / "Beta" / "Beta.md", f"---\npath: {self.work / 'beta'}\n---\nBETA-MOC\n")
        note(self.vault / "02 Knowledge" / "Huge.md", "UNRELATED-KNOWLEDGE\n" * 1000)
        # A throwaway vault, never the user's: the brain may write project cards into it.
        self.patches = [patch.dict(os.environ, {"ASRAR_BRAIN": str(self.vault), "ASRAR_BRAIN_DISABLED": "0",
                                                "ASRAR_OLD_VAULT": str(Path(self.temp.name) / "no-old-vault"),
                                                "ASRAR_BRAIN_DB": str(Path(self.temp.name) / "brain.db")}),
                        patch.object(session, "_sessions", session.OrderedDict())]
        for patcher in self.patches:
            patcher.start()
        notes.invalidate()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        notes.invalidate()
        self.temp.cleanup()

    def test_only_index_prefs_and_matching_project_are_injected(self):
        text, included = brain.build(str(self.work / "alpha" / "src"))
        self.assertIn("01 Projects/Alpha/Alpha.md", included)
        self.assertIn("[[Alpha]]", text)
        self.assertIn("be brief", text)
        self.assertIn("ALPHA-MOC", text)
        self.assertNotIn("BETA-MOC", text)
        self.assertNotIn("UNRELATED-KNOWLEDGE", text)
        self.assertNotIn("hidden hint", text)
        self.assertNotIn("type: moc", text)
        self.assertNotIn("Up: [[00 Home]]", text)

    def test_unrelated_workspace_gets_no_project(self):
        text, _ = brain.build(self.temp.name)
        self.assertNotIn("ALPHA-MOC", text)
        self.assertNotIn("BETA-MOC", text)
        self.assertIn("[[Alpha]]", text)

    def test_size_is_bounded_as_vault_grows(self):
        note(self.vault / "00 Home.md", "- [[Line]]\n" * 5000)
        note(self.vault / "01 Projects" / "Alpha" / "Alpha.md", f"---\npath: {self.work / 'alpha'}\n---\n" + "x\n" * 5000)
        self.assertLessEqual(len(brain.build(str(self.work / "alpha"))[0]), config.STATIC_LIMIT + 4)

    def test_context_is_frozen_per_session(self):
        first = brain.context("session-1", str(self.work / "alpha"))
        note(self.vault / "00 Home.md", "# Home\n- [[Changed]]\n")
        notes.invalidate()
        self.assertEqual(brain.context("session-1", str(self.work / "alpha")), first)
        self.assertIn("[[Changed]]", brain.context("session-2", str(self.work / "alpha")))

    def test_missing_vault_adds_nothing(self):
        with patch.dict(os.environ, {"ASRAR_BRAIN": str(Path(self.temp.name) / "absent")}):
            self.assertEqual(brain.build(str(self.work)), ("", []))
            self.assertEqual(brain.context("session-3", str(self.work)), "")


if __name__ == "__main__":
    unittest.main()
