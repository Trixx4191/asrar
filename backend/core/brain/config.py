"""Where the brain lives and how much it may spend. Read from the environment on every call so
evals and tests can point Asrār at a throwaway vault or switch the brain off."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_VAULT = "/mnt/sda5/ubuntu/Documents/Asrar-Brain"
DEFAULT_OLD_VAULT = "/mnt/sda5/ubuntu/Documents/Obsidian Vault"

STATIC_LIMIT = 7000        # chars frozen into the system prompt per session
SECTION_LIMIT = 2500       # chars per note inside the static slice
TURN_BUDGET = 3200         # chars (~800 tokens) of dynamic notes per turn
SEARCH_RESULTS = 3
MIN_SCORE = 3.0            # BM25 floor; below it nothing is attached
IDLE_DISTILL = 600         # seconds of quiet before a conversation is distilled
GARDEN_EVERY = 7 * 86400


def vault() -> Path:
    return Path(os.environ.get("ASRAR_BRAIN") or DEFAULT_VAULT)


def old_vault() -> Path:
    return Path(os.environ.get("ASRAR_OLD_VAULT") or DEFAULT_OLD_VAULT)


def db_path() -> Path:
    return Path(os.environ.get("ASRAR_BRAIN_DB") or ROOT / "data" / "brain.db")


def enabled() -> bool:
    return os.environ.get("ASRAR_BRAIN_DISABLED") != "1" and (vault() / "00 Home.md").is_file()


def distill_enabled() -> bool:
    return enabled() and os.environ.get("ASRAR_BRAIN_DISTILL", "1") != "0"
