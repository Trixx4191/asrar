"""Vault notes: parsing, an mtime-keyed cache, and small safe writers."""
from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from . import config

SKIP_DIRS = {".obsidian", ".git", ".trash", "Templates"}
ARCHIVE = "06 Archive"
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HEADING = re.compile(r"^#+\s")


@dataclass
class Note:
    path: Path
    rel: str
    meta: dict
    body: str
    mtime: float
    title: str = field(init=False)

    def __post_init__(self):
        self.title = self.path.stem

    @property
    def kind(self) -> str:
        return str(self.meta.get("type") or "")

    @property
    def archived(self) -> bool:
        return self.rel.startswith(ARCHIVE + "/")

    def listed(self, key) -> list[str]:
        value = self.meta.get(key)
        if value is None:
            return []
        return [str(item) for item in value] if isinstance(value, list) else [str(value)]

    @property
    def summary(self) -> str:
        if self.meta.get("summary"):
            return str(self.meta["summary"]).strip()
        for line in clean(self.body).splitlines():
            line = line.strip("-*> ").strip()
            if line and not _HEADING.match(line) and not line.startswith(("```", "|")):
                return line[:160]
        return ""


def parse(text: str) -> tuple[dict, str]:
    match = _FRONTMATTER.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), text[match.end():]


def clean(body: str) -> str:
    body = _COMMENT.sub("", body)
    body = "\n".join(line for line in body.splitlines() if not line.startswith("Up: "))
    return re.sub(r"\n{3,}", "\n\n", body).strip()


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n…(truncated — open the note for more)"


_cache: dict[Path, Note] = {}
_state = {"version": 0, "scanned": 0.0, "root": None}


def version() -> int:
    all_notes()
    return _state["version"]


def all_notes(include_archive: bool = False) -> list[Note]:
    """Every note, re-reading only files whose mtime changed. Scans at most every 2 seconds."""
    root = config.vault()
    if _state["root"] != root:
        _cache.clear()
        _state.update(root=root, scanned=0.0, version=_state["version"] + 1)
    if time.monotonic() - _state["scanned"] > 2:
        seen, changed = set(), False
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
            for name in filenames:
                if not name.endswith(".md"):
                    continue
                path = Path(dirpath) / name
                seen.add(path)
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                cached = _cache.get(path)
                if cached and cached.mtime == mtime:
                    continue
                try:
                    meta, body = parse(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError):
                    continue
                _cache[path] = Note(path, path.relative_to(root).as_posix(), meta, body, mtime)
                changed = True
        for gone in set(_cache) - seen:
            del _cache[gone]
            changed = True
        if changed:
            _state["version"] += 1
        _state["scanned"] = time.monotonic()
    return [note for note in _cache.values() if include_archive or not note.archived]


def get(rel: str) -> Note | None:
    path = config.vault() / rel
    all_notes()
    note = _cache.get(path)
    if note is None and path.is_file():
        meta, body = parse(path.read_text(encoding="utf-8"))
        note = Note(path, rel, meta, body, path.stat().st_mtime)
    return note


def invalidate() -> None:
    _state["scanned"] = 0.0


def today() -> str:
    return date.today().isoformat()


def slug(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", title).strip()
    return re.sub(r"\s+", " ", cleaned)[:80].strip() or "Untitled"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".asrar-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    invalidate()


def render(meta: dict, body: str) -> str:
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=1000).strip()
    return f"---\n{front}\n---\n\n{body.strip()}\n"


def write(rel: str, meta: dict, body: str) -> Path:
    path = config.vault() / rel
    _atomic_write(path, render(meta, body))
    return path


def update_meta(path: Path, **changes) -> None:
    meta, body = parse(path.read_text(encoding="utf-8"))
    meta.update(changes)
    _atomic_write(path, render(meta, body.lstrip("\n")))


def replace_block(path: Path, name: str, content: str, after_heading: str | None = None) -> None:
    """Rewrite the generated block <!-- name:start -->…<!-- name:end --> leaving hand-written text alone."""
    text = path.read_text(encoding="utf-8")
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    block = f"{start}\n{content.strip()}\n{end}"
    if start in text and end in text:
        text = text[:text.index(start)] + block + text[text.index(end) + len(end):]
    elif after_heading and re.search(rf"^{re.escape(after_heading)}\s*$", text, re.M):
        text = re.sub(rf"^({re.escape(after_heading)}\s*)$", lambda m: m.group(1) + "\n" + block, text, count=1, flags=re.M)
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    _atomic_write(path, text)


def add_link(path: Path, heading: str, line: str, keep: int | None = None) -> None:
    """Insert a bullet right under `heading` (creating it) unless the same link is already there."""
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    link = re.search(r"\[\[[^\]]+\]\]", line)
    if link and link.group(0) in text:
        return
    lines = text.splitlines()
    try:
        at = next(i for i, value in enumerate(lines) if value.strip() == heading)
    except StopIteration:
        lines += ["", heading]
        at = len(lines) - 1
    lines.insert(at + 1, line)
    if keep:
        bullets, index = [], at + 1
        while index < len(lines) and (lines[index].startswith("- ") or lines[index].lstrip().startswith("<!--")):
            if lines[index].startswith("- "):
                bullets.append(index)
            index += 1
        for index in reversed(bullets[keep:]):
            del lines[index]
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")
