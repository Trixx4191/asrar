"""Project instruction files (AGENTS.md, CLAUDE.md) for the system prompt.

Like Codex and Claude Code, Asrār reads instructions from the workspace and
its parent folders (outermost first, so nested files refine broader ones),
plus a personal file at ~/.asrar/AGENTS.md. In each folder AGENTS.md wins
over CLAUDE.md; AGENTS.override.md wins over both.
"""

from __future__ import annotations

from pathlib import Path

NAMES = ("AGENTS.override.md", "AGENTS.md", "CLAUDE.md")
MAX_FILE_CHARS = 12000
MAX_TOTAL_CHARS = 24000
_cache: dict[tuple, str] = {}


def _files(workspace: Path) -> list[Path]:
    found = []
    home = Path.home().resolve()
    personal = home / ".asrar" / "AGENTS.md"
    if personal.is_file():
        found.append(personal)
    chain = [workspace, *workspace.parents]
    for folder in reversed(chain):
        if folder == Path(folder.anchor):
            continue  # never read /AGENTS.md
        for name in NAMES:
            candidate = folder / name
            if candidate.is_file():
                found.append(candidate)
                break
    return found


def load(workspace: str | Path) -> str:
    """Instruction text for ``workspace``; "" when no file exists."""
    root = Path(workspace).expanduser().resolve()
    files = _files(root)
    try:
        key = (str(root), tuple((str(path), path.stat().st_mtime_ns) for path in files))
    except OSError:
        key = None
    if key is not None and key in _cache:
        return _cache[key]
    sections, total = [], 0
    for path in reversed(files):  # nearest first when trimming to the budget
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + f"\n…[truncated; read {path} for the rest]"
        if total + len(text) > MAX_TOTAL_CHARS:
            break
        total += len(text)
        sections.insert(0, f"<instructions source=\"{path}\">\n{text}\n</instructions>")
    result = ""
    if sections:
        result = ("Project instructions from the user's instruction files. Follow them; files from "
                  "deeper folders take precedence over broader ones, and the user's direct "
                  "requests take precedence over all of them.\n" + "\n".join(sections))
    if key is not None:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = result
    return result
