"""The brain's runtime surface: what goes into the model's context, and when.

Two layers keep this cheap:
- a static slice (rules, Home index, preferences, the current project's MOC + card) frozen per session
  in the system prompt, so it is cached and vault edits mid-chat never invalidate the prompt cache;
- dynamic notes attached to the user message or a tool result only when relevant: search hits for the
  message, notes anchored to a file the model just touched, known fixes for an error it just hit.
Every dynamic note is shown at most once per session and all of them share a per-turn budget.
"""
from __future__ import annotations

import fnmatch
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import cards, config, fixes, layout, notes, search, usage

RULES = """\
ASRAR-BRAIN — your second brain, an Obsidian vault at {vault}. Use it to be faster and more accurate, not as reading material.
- The index below is all you get up front. Relevant notes are attached automatically as [brain] blocks: to your message (search), to a file you open (notes anchored to it) and to a failed command (known fixes). Trust them over re-deriving; open a note only when its summary is not enough. Never browse or bulk-read the vault.
- A ⚠ stale note's source changed since it was verified: check before relying on it, then fix the note and its `verified:` date.
- Session logs, decisions, gotchas, fixes and your corrections are captured in the background after the chat — don't spend the turn writing them. Write to the vault yourself only when the user asks ("/remember X" or "remember X": file X and reply with one line saying where) or to fix a wrong note.
- When you do write: project → 01 Projects/<Name>/; general → 02 Knowledge/; preferences → 05 People & Prefs/Working Preferences.md. Short notes with frontmatter (type, created, updated, verified, tags, summary; `files:` globs to anchor it to code; `source:` for what it's based on), an "Up: [[MOC]]" line, absolute dates, no secrets, never delete (move to 06 Archive/), don't git commit."""


@dataclass
class _Session:
    static: str | None = None
    shown: set = field(default_factory=set)
    turn_left: int = config.TURN_BUDGET
    turn_shown: int = 0
    pending_fixes: list = field(default_factory=list)


_sessions: OrderedDict[str, _Session] = OrderedDict()
MAX_SESSIONS = 256


def _session(key: str) -> _Session:
    state = _sessions.get(key)
    if state is None:
        state = _sessions[key] = _Session()
        while len(_sessions) > MAX_SESSIONS:
            _sessions.popitem(last=False)
    _sessions.move_to_end(key)
    return state


def _section(title: str, rel: str) -> str:
    note = notes.get(rel)
    return f"## {title}\n" + notes.clip(notes.clean(note.body), config.SECTION_LIMIT) if note else ""


def build(workspace: str | None) -> tuple[str, list[str]]:
    """The static slice and the notes it contains."""
    if not config.enabled():
        return "", []
    moc = cards.ensure(workspace)
    parts, included = [RULES.format(vault=config.vault()), _section("Index (00 Home)", layout.HOME)], [layout.HOME]
    if moc:
        parts.append(_section(f"Current project ({moc.rel})", moc.rel))
        included.append(moc.rel)
    prefs = _section("Working preferences", layout.PREFS)
    if prefs:
        parts.append(prefs)
        included.append(layout.PREFS)
    return "\n\n" + "\n\n".join(filter(None, parts))[:config.STATIC_LIMIT] + "\n\n", included


def context(key: str | None, workspace: str | None) -> str:
    """Static slice for this session: built on the first turn, identical on every resumed turn."""
    if not key:
        return build(workspace)[0]
    state = _session(key)
    if state.static is None:
        state.static, included = build(workspace)
        state.shown.update(included)
    return state.static


def _stale(note: notes.Note) -> str | None:
    """The `verified:` date when a source file (or a literal `files:` path) changed after it."""
    verified = note.meta.get("verified")
    if not verified:
        return None
    try:
        cutoff = datetime.fromisoformat(str(verified)).timestamp() + 86400
    except ValueError:
        return None
    moc = cards.moc_for_note(note)
    root = cards.project_root(moc) if moc else None
    for source in note.listed("source") + [item for item in note.listed("files") if not any(c in item for c in "*?[")]:
        path = Path(source).expanduser()
        if not path.is_absolute():
            if not root:
                continue
            path = root / source
        try:
            if path.stat().st_mtime > cutoff:
                return str(verified)
        except OSError:
            continue
    return None


def _render(note: notes.Note, full: bool = False) -> str:
    stale = _stale(note)
    line = f"- [[{note.title}]] ({note.rel}) — {note.summary or 'no summary'}"
    if stale:
        line += f" ⚠ stale: source changed since verified {stale}"
    body = notes.clean(note.body)
    if full and len(body) <= 900:
        line += "\n" + "\n".join("    " + row for row in body.splitlines())
    return line


def _offer(key: str, candidates: list[notes.Note], heading: str, kind: str, full: bool = False) -> str:
    state = _session(key)
    lines = []
    for note in candidates:
        if note.rel in state.shown:
            continue
        text = _render(note, full)
        if len(text) > state.turn_left:
            text = _render(note)
            if len(text) > state.turn_left:
                break
        state.turn_left -= len(text)
        state.shown.add(note.rel)
        lines.append(text)
        usage.record_injection(key, [note.rel], kind)
    state.turn_shown += len(lines)
    return f"[brain] {heading}\n" + "\n".join(lines) if lines else ""


def attach(key: str, message: str, workspace: str | None = None) -> str:
    """Search hits for this message, to append to the user turn. Starts a new turn budget."""
    if not config.enabled():
        return ""
    state = _session(key)
    if state.static is None:
        context(key, workspace)
    state.turn_left, state.turn_shown = config.TURN_BUDGET, 0
    hits = [note for note, _ in search.search(message, exclude=state.shown)]
    block = _offer(key, hits, "Notes relevant to this message (summaries; open a note only if needed):", "search")
    return "\n\n" + block if block else ""


def on_file(key: str, path: str | Path) -> str:
    """Notes whose `files:` globs match a file the model just read or edited."""
    if not config.enabled():
        return ""
    path = Path(path)
    vault = config.vault()
    if vault in path.parents:
        usage.record_use(key, path.relative_to(vault).as_posix())
        return ""
    target = path.as_posix()
    anchored = []
    for note in notes.all_notes():
        for pattern in note.listed("files"):
            pattern = pattern.strip()
            if pattern and (fnmatch.fnmatch(target, pattern) if pattern.startswith("/")
                            else fnmatch.fnmatch(target, "*/" + pattern.lstrip("./"))):
                anchored.append(note)
                break
    return _offer(key, anchored, f"Notes about {path.name}:", "file", full=True)


def on_error(key: str, error_text: str) -> str:
    """Known fixes for an error a tool just returned."""
    if not config.enabled():
        return ""
    found = fixes.lookup(error_text)
    block = _offer(key, found, "Known fix for this error:", "fix", full=True)
    if block:
        _session(key).pending_fixes = [note.rel for note in found]
    return block


def on_tool(key: str, name: str, path: Path | None = None, success: bool = True) -> str:
    """Post-tool hook entry: file anchors for file tools, and credit for a fix that just worked."""
    state = _session(key)
    if name in fixes.SHELL_TOOLS and success and state.pending_fixes:
        for rel in state.pending_fixes:
            usage.record_use(key, rel, "applied")
        state.pending_fixes = []
    if path is not None and name in {"Read", "Edit", "Write", "NotebookEdit", "read_file", "edit_file", "write_file"}:
        return on_file(key, path)
    return ""


def end_turn(key: str, runtime: str, calls: list[dict], workspace: str | None = None, *,
             usage_info: dict | None = None, num_turns: int = 0, duration_ms: int = 0) -> list[str]:
    """Record the turn's cost and capture fail→success fixes from it."""
    state = _session(key)
    usage.record_turn(key, runtime, injected=state.turn_shown, tool_calls=len(calls),
                      failed_calls=sum(1 for call in calls if call.get("success") is False),
                      num_turns=num_turns, usage=usage_info, duration_ms=duration_ms)
    if not config.enabled():
        return []
    moc = cards.find_moc(workspace)
    try:
        return fixes.capture(calls, moc.path.stem if moc else None)
    except OSError:
        return []
