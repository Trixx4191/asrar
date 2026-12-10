"""The vault's fixed index notes, created on demand so every note stays reachable from Home."""
from __future__ import annotations

from . import config, notes

HOME = "00 Home.md"
KNOWLEDGE_MOC = "02 Knowledge/Knowledge.md"
PREFS = "05 People & Prefs/Working Preferences.md"
CANDIDATES = "05 People & Prefs/Preference Candidates.md"
HEALTH = "02 Knowledge/Brain Health.md"


def ensure_knowledge_moc() -> None:
    path = config.vault() / KNOWLEDGE_MOC
    if not path.is_file():
        notes.write(KNOWLEDGE_MOC, {"type": "moc", "tags": ["moc"]},
                    "Up: [[00 Home]]\n\n# Knowledge\n\nDurable facts, how-tos and decisions that outlive one project.\n\n## Notes\n")
        notes.add_link(config.vault() / HOME, "## Knowledge", "- [[Knowledge]] — general facts, how-tos, fixes")
