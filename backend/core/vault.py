"""An encrypted local vault for details the user hands Asrār (passwords etc.).

Secrets are encrypted with Fernet; the key lives in ``data/vault.key``
(owner-only permissions) and the entries in ``data/vault.json``. The model
never sees a secret: it gets a reference like ``{{secret:ab12cd34}}``, and
the browser swaps that for the real value only at the moment it types it.
Plain details (an email, a username) are stored the same way, so a later
"log me in to X" can reuse them without asking again.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
KEY_PATH = Path(os.environ.get("ASRAR_VAULT_KEY") or DATA_DIR / "vault.key")
VAULT_PATH = Path(os.environ.get("ASRAR_VAULT") or DATA_DIR / "vault.json")

REF_RE = re.compile(r"\{\{secret:([0-9a-f]{8,32})\}\}")
_lock = threading.Lock()


def ref(entry_id: str) -> str:
    return "{{secret:%s}}" % entry_id


def _fernet() -> Fernet:
    if not KEY_PATH.exists():
        KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(Fernet.generate_key())
    return Fernet(KEY_PATH.read_bytes().strip())


def _load() -> dict:
    try:
        data = json.loads(VAULT_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    VAULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = VAULT_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=1)
    os.replace(tmp, VAULT_PATH)


def _norm_site(site: str | None) -> str:
    site = (site or "").strip().lower()
    site = re.sub(r"^[a-z]+://", "", site)
    site = site.split("/")[0]
    return site[4:] if site.startswith("www.") else site


def store(value: str, label: str, site: str | None = None, field: str | None = None,
          secret: bool = True) -> str:
    """Save a value and return its entry id. A value for the same site and
    field replaces the old one, so details stay current."""
    site_key, field_key = _norm_site(site), (field or label or "").strip().lower()
    with _lock:
        data = _load()
        if site_key and field_key:
            for old_id, entry in list(data.items()):
                if entry.get("site") == site_key and entry.get("field") == field_key:
                    del data[old_id]
        entry_id = uuid.uuid4().hex[:12]
        data[entry_id] = {
            "label": (label or field_key or "detail")[:120], "site": site_key, "field": field_key[:80],
            "secret": bool(secret), "created": time.time(),
            "value": _fernet().encrypt(str(value).encode()).decode(),
        }
        _save(data)
    return entry_id


def reveal(entry_id: str) -> str | None:
    entry = _load().get(entry_id)
    if not entry:
        return None
    try:
        return _fernet().decrypt(entry["value"].encode()).decode()
    except (InvalidToken, KeyError, ValueError):
        return None


def for_site(site: str) -> dict[str, dict]:
    """Saved details for a site, keyed by field: {field: {id, label, secret}}."""
    site_key = _norm_site(site)
    if not site_key:
        return {}
    return {entry["field"]: {"id": entry_id, "label": entry["label"], "secret": entry.get("secret", True)}
            for entry_id, entry in _load().items() if entry.get("site") == site_key}


def list_entries() -> list[dict]:
    """Every entry without its value, newest first (for Settings)."""
    items = [{"id": entry_id, "label": entry.get("label"), "site": entry.get("site"),
              "field": entry.get("field"), "secret": entry.get("secret", True), "created": entry.get("created")}
             for entry_id, entry in _load().items()]
    return sorted(items, key=lambda item: item.get("created") or 0, reverse=True)


def delete(entry_id: str) -> bool:
    with _lock:
        data = _load()
        if entry_id not in data:
            return False
        del data[entry_id]
        _save(data)
    return True


def delete_site(site: str) -> int:
    site_key = _norm_site(site)
    with _lock:
        data = _load()
        doomed = [entry_id for entry_id, entry in data.items() if entry.get("site") == site_key]
        for entry_id in doomed:
            del data[entry_id]
        if doomed:
            _save(data)
    return len(doomed)


def substitute(text: str) -> tuple[str, list[str]]:
    """Replace every {{secret:id}} in text with its value. Returns the new text
    and the revealed values (so callers can scrub them from output)."""
    revealed: list[str] = []

    def swap(match: re.Match) -> str:
        value = reveal(match.group(1))
        if value is None:
            raise KeyError(match.group(1))
        revealed.append(value)
        return value

    return REF_RE.sub(swap, text), revealed


def scrub(text: str, values: list[str]) -> str:
    """Blank out revealed secret values from text going back to the model."""
    for value in sorted(set(v for v in values if v and len(v) >= 3), key=len, reverse=True):
        text = text.replace(value, "••••••")
    return text
