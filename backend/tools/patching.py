"""Multi-edit, Codex-style patches, and helpful messages when an edit misses.

``apply_patch`` accepts the format Codex models are trained to write::

    *** Begin Patch
    *** Add File: path/new.py
    +line
    *** Update File: path/old.py
    *** Move to: path/renamed.py
    @@ def anchor_line():
     context
    -removed
    +added
    *** Delete File: path/gone.py
    *** End Patch

Every change in a patch (or a multi_edit call) is computed in memory first;
nothing is written unless all of it applies.
"""

from __future__ import annotations

import difflib
import os
from dataclasses import dataclass, field
from pathlib import Path

MAX_HINT_LINES = 12
_PUNCTUATION = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
    " ": " ", "…": "...",
})


class PatchError(ValueError):
    pass


# ─────────────────────────────────────────────────────────────
# Near-miss hints
# ─────────────────────────────────────────────────────────────

def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def closest_match_hint(content: str, target: str) -> str:
    """Explain the nearest region of ``content`` to a missed ``target``."""
    lines = content.splitlines()
    wanted = target.splitlines() or [target]
    if not lines or not target.strip():
        return ""
    size = len(wanted)
    flat_target = _norm_ws(target)
    # Same text apart from whitespace or typographic punctuation.
    for start in range(0, max(1, len(lines) - size + 1)):
        window = "\n".join(lines[start:start + size])
        if _norm_ws(window) == flat_target or _norm_ws(window.translate(_PUNCTUATION)) == _norm_ws(target.translate(_PUNCTUATION)):
            return (f"\nlines {start + 1}-{start + size} contain this text with different whitespace, "
                    f"indentation or quote characters:\n" + _numbered(lines, start, size) +
                    "\nCopy the exact text (without the line-number prefix) into old_string.")
    step = max(1, (len(lines) - size + 1) // 4000)
    joined_target = "\n".join(wanted)
    scored = []
    for start in range(0, max(1, len(lines) - size + 1), step):
        matcher = difflib.SequenceMatcher(None, "\n".join(lines[start:start + size]), joined_target, autojunk=False)
        scored.append((matcher.quick_ratio(), start))
    best_ratio, best_start = 0.0, 0
    for _, start in sorted(scored, reverse=True)[:8]:
        ratio = difflib.SequenceMatcher(None, "\n".join(lines[start:start + size]), joined_target, autojunk=False).ratio()
        if ratio > best_ratio:
            best_ratio, best_start = ratio, start
    if best_ratio < 0.5:
        return "\nNo similar text was found; the file may have changed. Read it again before editing."
    return (f"\nThe most similar text ({best_ratio:.0%} similar) is at lines {best_start + 1}-{best_start + size}:\n"
            + _numbered(lines, best_start, size) + "\nRead the file again and copy the exact current text.")


def _numbered(lines: list[str], start: int, size: int) -> str:
    shown = lines[start:start + min(size, MAX_HINT_LINES)]
    rows = [f"{start + index + 1:>6}\t{line}" for index, line in enumerate(shown)]
    if size > MAX_HINT_LINES:
        rows.append(f"      \t… ({size - MAX_HINT_LINES} more lines)")
    return "\n".join(rows)


# ─────────────────────────────────────────────────────────────
# Exact string replacement (shared by edit_file and multi_edit)
# ─────────────────────────────────────────────────────────────

def replace_text(content: str, old: str, new: str, replace_all: bool = False) -> tuple[str, int]:
    """Replace ``old`` with ``new``; raise PatchError with a hint on a miss."""
    if old == new:
        raise PatchError("old_string and new_string are identical; nothing to change.")
    if old == "":
        raise PatchError("old_string is empty. Use write_file to create a file, or include existing text to anchor the edit.")
    count = content.count(old)
    if count == 0 and "\r\n" in content and "\r\n" not in old:
        crlf_old, crlf_new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if content.count(crlf_old):
            return replace_text(content, crlf_old, crlf_new, replace_all)
    if count == 0:
        raise PatchError("old_string was not found in the file. It must match the current content exactly, "
                         "including whitespace and indentation." + closest_match_hint(content, old))
    if count > 1 and not replace_all:
        first = content[:content.index(old)].count("\n") + 1
        raise PatchError(f"old_string matches {count} places (first at line {first}). Include more surrounding "
                         "context to make it unique, or pass replace_all=true to change every occurrence.")
    return (content.replace(old, new) if replace_all else content.replace(old, new, 1)), (count if replace_all else 1)


def multi_edit_text(content: str, edits: list[dict]) -> tuple[str, int]:
    """Apply edits in order to ``content``; any failure aborts all of them."""
    if not isinstance(edits, list) or not edits:
        raise PatchError("edits must be a non-empty list of {old_string, new_string, replace_all?} objects.")
    total = 0
    for number, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict) or "old_string" not in edit or "new_string" not in edit:
            raise PatchError(f"edit {number} needs old_string and new_string.")
        try:
            content, count = replace_text(content, str(edit["old_string"]), str(edit["new_string"]),
                                          bool(edit.get("replace_all", False)))
        except PatchError as error:
            raise PatchError(f"edit {number} of {len(edits)} failed, so no edits were applied: {error}") from None
        total += count
    return content, total


# ─────────────────────────────────────────────────────────────
# Codex apply_patch format
# ─────────────────────────────────────────────────────────────

@dataclass
class Hunk:
    anchors: list[str] = field(default_factory=list)
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    at_eof: bool = False


@dataclass
class FileChange:
    kind: str              # "add", "update" or "delete"
    path: str
    move_to: str | None = None
    content: list[str] = field(default_factory=list)   # for "add"
    hunks: list[Hunk] = field(default_factory=list)


def parse_patch(text: str) -> list[FileChange]:
    lines = text.replace("\r\n", "\n").strip("\n").split("\n")
    # Tolerate a fenced block or a heredoc wrapper around the patch.
    while lines and not lines[0].startswith("*** Begin Patch"):
        lines.pop(0)
    if not lines:
        raise PatchError("The patch must start with '*** Begin Patch'.")
    try:
        end = next(index for index in range(len(lines) - 1, -1, -1) if lines[index].strip() == "*** End Patch")
    except StopIteration:
        raise PatchError("The patch must end with '*** End Patch'.") from None
    body = lines[1:end]
    changes: list[FileChange] = []
    index = 0
    while index < len(body):
        line = body[index]
        if line.startswith("*** Add File: "):
            change = FileChange("add", line[len("*** Add File: "):].strip())
            index += 1
            while index < len(body) and not body[index].startswith("*** "):
                if not body[index].startswith("+"):
                    raise PatchError(f"Added file {change.path}: every line must start with '+' (got {body[index][:40]!r}).")
                change.content.append(body[index][1:])
                index += 1
            changes.append(change)
        elif line.startswith("*** Delete File: "):
            changes.append(FileChange("delete", line[len("*** Delete File: "):].strip()))
            index += 1
        elif line.startswith("*** Update File: "):
            change = FileChange("update", line[len("*** Update File: "):].strip())
            index += 1
            if index < len(body) and body[index].startswith("*** Move to: "):
                change.move_to = body[index][len("*** Move to: "):].strip()
                index += 1
            hunk = Hunk()
            while index < len(body) and not (body[index].startswith("*** ") and body[index].strip() != "*** End of File"):
                row = body[index]
                if row.startswith("@@"):
                    if hunk.old or hunk.new:
                        change.hunks.append(hunk)
                        hunk = Hunk()
                    anchor = row[2:].strip()
                    if anchor.endswith("@@"):
                        anchor = anchor[:-2].strip()
                    if anchor:
                        hunk.anchors.append(anchor)
                elif row.strip() == "*** End of File":
                    hunk.at_eof = True
                elif row.startswith("+"):
                    hunk.new.append(row[1:])
                elif row.startswith("-"):
                    hunk.old.append(row[1:])
                elif row.startswith(" ") or row == "":
                    hunk.old.append(row[1:])
                    hunk.new.append(row[1:])
                else:
                    raise PatchError(f"Update of {change.path}: unexpected line {row[:60]!r}; hunk lines start with ' ', '+' or '-'.")
                index += 1
            if hunk.old or hunk.new:
                change.hunks.append(hunk)
            if not change.hunks and not change.move_to:
                raise PatchError(f"Update of {change.path} has no changes.")
            changes.append(change)
        elif not line.strip():
            index += 1
        else:
            raise PatchError(f"Unexpected patch line {line[:60]!r}; expected '*** Add File:', '*** Update File:' or '*** Delete File:'.")
    if not changes:
        raise PatchError("The patch contains no file changes.")
    return changes


def _find(lines: list[str], target: list[str], start: int, at_eof: bool) -> int:
    """Index where ``target`` occurs at or after ``start`` (fuzzier on each pass)."""
    if not target:
        return len(lines) if at_eof else start
    passes = (lambda s: s, lambda s: s.rstrip(), lambda s: s.strip(),
              lambda s: s.strip().translate(_PUNCTUATION))
    size = len(target)
    for normalize in passes:
        wanted = [normalize(line) for line in target]
        positions = [len(lines) - size] if at_eof else range(start, len(lines) - size + 1)
        for position in positions:
            if position >= 0 and [normalize(line) for line in lines[position:position + size]] == wanted:
                return position
    return -1


def _apply_hunks(path: str, original: str, hunks: list[Hunk]) -> str:
    lines = original.split("\n")
    trailing_newline = original.endswith("\n")
    if trailing_newline:
        lines.pop()
    cursor = 0
    for number, hunk in enumerate(hunks, start=1):
        for anchor in hunk.anchors:
            found = _find(lines, [anchor], cursor, False)
            if found < 0:
                found = _find(lines, [anchor], 0, False)
            if found < 0:
                raise PatchError(f"{path}, hunk {number}: anchor line {anchor!r} was not found." +
                                 closest_match_hint("\n".join(lines), anchor))
            cursor = found + 1
        if not hunk.old and not hunk.anchors:
            position = len(lines)  # pure addition without context: append
        else:
            position = _find(lines, hunk.old, cursor, hunk.at_eof)
        if position < 0 and hunk.old:
            position = _find(lines, hunk.old, 0, hunk.at_eof)
        if position < 0:
            raise PatchError(f"{path}, hunk {number}: these lines were not found:\n" + "\n".join(hunk.old[:8]) +
                             closest_match_hint("\n".join(lines), "\n".join(hunk.old)))
        lines[position:position + len(hunk.old)] = hunk.new
        cursor = position + len(hunk.new)
    text = "\n".join(lines)
    return text + "\n" if trailing_newline or (lines and not original) else text


@dataclass
class PatchResult:
    summary: str
    diffs: list[tuple[str, str]]       # (path, unified diff)
    changed: list[str]                 # absolute paths written or deleted


def unified_diff(label: str, before: str, after: str, max_lines: int = 400) -> str:
    rows = list(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                     fromfile=f"a/{label}", tofile=f"b/{label}"))
    if len(rows) > max_lines:
        rows = rows[:max_lines] + [f"\n... diff truncated ({len(rows) - max_lines} more lines) ...\n"]
    return "".join(rows)


def apply_patch(text: str, resolve) -> PatchResult:
    """Apply a Codex-format patch; ``resolve(path)`` maps patch paths to files."""
    changes = parse_patch(text)
    planned: dict[Path, str | None] = {}   # final content, or None to delete
    labels: dict[Path, str] = {}
    before: dict[Path, str] = {}
    notes: list[str] = []

    def current(path: Path) -> str | None:
        if path in planned:
            return planned[path]
        if path.is_file():
            if path not in before:
                before[path] = path.read_text(encoding="utf-8", errors="replace")
            return before[path]
        return None

    for change in changes:
        path = Path(resolve(change.path))
        labels[path] = change.path
        existing = current(path)
        if change.kind == "add":
            if existing is not None:
                raise PatchError(f"Cannot add {change.path}: it already exists. Use '*** Update File:' instead.")
            planned[path] = "\n".join(change.content) + ("\n" if change.content else "")
            notes.append(f"added {change.path}")
        elif change.kind == "delete":
            if existing is None:
                raise PatchError(f"Cannot delete {change.path}: file not found.")
            planned[path] = None
            notes.append(f"deleted {change.path}")
        else:
            if existing is None:
                raise PatchError(f"Cannot update {change.path}: file not found. Use '*** Add File:' for new files.")
            updated = _apply_hunks(change.path, existing, change.hunks) if change.hunks else existing
            if change.move_to:
                target = Path(resolve(change.move_to))
                if current(target) is not None and target != path:
                    raise PatchError(f"Cannot move {change.path} to {change.move_to}: the destination exists.")
                planned[path] = None
                planned[target] = updated
                labels[target] = change.move_to
                notes.append(f"moved {change.path} → {change.move_to}")
            else:
                planned[path] = updated
                old_count = len(existing.splitlines())
                new_count = len(updated.splitlines())
                notes.append(f"updated {change.path} ({len(change.hunks)} hunk{'s' if len(change.hunks) != 1 else ''}, {new_count - old_count:+d} lines)")

    diffs, changed = [], []
    for path, content in planned.items():
        old = before.get(path, "")
        if content is None:
            if path.exists():
                path.unlink()
            diffs.append((labels[path], unified_diff(labels[path], old, "")))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.asrar-tmp")
            temporary.write_text(content, encoding="utf-8")
            if path.exists():
                os.chmod(temporary, path.stat().st_mode & 0o7777)
            os.replace(temporary, path)
            diffs.append((labels[path], unified_diff(labels[path], old, content)))
        changed.append(str(path))
    return PatchResult("Patch applied: " + "; ".join(notes), diffs, changed)
