"""Deliver files to the user.

Asrār runs locally, so "sending" a file means registering it here and letting
the desktop UI offer it as a download served over localhost. A file is only
served once a tool has explicitly offered it (by id), never by arbitrary path,
and the registry is persisted so download links survive a backend restart.
"""
import contextvars
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from threading import RLock

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "data" / "deliveries.json"
_lock = RLock()
_MAX_ENTRIES = 500

# Files offered during the tool call currently running, drained by the agent so
# it can emit a download card right after the tool result (mirrors the diff var).
_offered_var: contextvars.ContextVar[list | None] = contextvars.ContextVar("_offered", default=None)


def _load() -> dict:
    try:
        return json.loads(REGISTRY_PATH.read_text())
    except Exception:
        return {}


def _save(reg: dict) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=REGISTRY_PATH.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(reg, handle)
            handle.close()
            os.replace(tmp, REGISTRY_PATH)
        finally:
            tmp.unlink(missing_ok=True)


def register(path: str, name: str | None = None) -> dict:
    """Make a file downloadable. Returns {id, name, size, url}."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(path)
    fid = secrets.token_urlsafe(12)
    entry = {"id": fid, "path": str(p), "name": name or p.name,
             "size": p.stat().st_size, "created_at": time.time()}
    with _lock:
        reg = _load()
        reg[fid] = entry
        if len(reg) > _MAX_ENTRIES:  # drop the oldest
            for key in sorted(reg, key=lambda k: reg[k].get("created_at", 0))[:len(reg) - _MAX_ENTRIES]:
                reg.pop(key, None)
        _save(reg)
    return {"id": fid, "name": entry["name"], "size": entry["size"], "url": f"/files/{fid}"}


def resolve(file_id: str) -> dict | None:
    """The registry entry for a download id, or None if unknown or gone."""
    with _lock:
        entry = _load().get(file_id)
    if not entry or not Path(entry["path"]).is_file():
        return None
    return entry


def offer(path: str, name: str | None = None) -> dict:
    """Register a file AND record it as offered by the running tool call."""
    info = register(path, name)
    _offered_var.set([*(_offered_var.get() or []), info])
    return info


def take_offered() -> list:
    """Consume the files offered by the most recent tool call (one-shot)."""
    offered = _offered_var.get() or []
    _offered_var.set(None)
    return list(offered)
