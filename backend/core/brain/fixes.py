"""Known fixes for known errors.

An error is reduced to a signature (its key lines with paths, numbers and long quoted values
erased) so the same failure in another folder still matches. Fix notes live in
02 Knowledge/Fixes and are matched by `signatures:` or by `match:` substrings. New ones are
captured automatically from turns where a shell command failed and a later one succeeded.
"""
from __future__ import annotations

import difflib
import hashlib
import re

from . import config, notes

FIX_DIR = "02 Knowledge/Fixes"
FIX_MOC = f"{FIX_DIR}/Fixes.md"
SHELL_TOOLS = {"Bash", "run_command"}
_HINT = re.compile(r"error|fatal|failed|failure|denied|not found|no such|cannot|can't|could not|unable|invalid|"
                   r"exception|traceback|refused|timed out|reset by|unknown|missing|no module|not installed|"
                   r"dubious|permission|command not found|syntax", re.I)
_NOISE = re.compile(r"^(exit code \d+|shell cwd was reset.*)$", re.I)


def key_lines(text: str, limit: int = 3) -> list[str]:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip() and not _NOISE.match(line.strip())]
    hits = [line for line in lines if _HINT.search(line)]
    return (hits or lines[-1:])[-limit:]


def normalize(line: str) -> str:
    line = re.sub(r"https?://\S+", "<url>", line)
    line = re.sub(r"(?:~|\.{0,2})?/[^\s'\"]+", "<path>", line)
    line = re.sub(r"(['\"])[^'\"]{31,}\1", "<s>", line)
    line = re.sub(r"\b[0-9a-f]{7,}\b", "<hex>", line, flags=re.I)
    line = re.sub(r"\d+", "<n>", line)
    return re.sub(r"\s+", " ", line).strip().lower()


def signature(text: str) -> str | None:
    lines = key_lines(text)
    if not lines:
        return None
    return hashlib.sha1("\n".join(normalize(line) for line in lines).encode()).hexdigest()[:12]


def fix_notes() -> list[notes.Note]:
    return [note for note in notes.all_notes() if note.kind == "fix"]


def lookup(error_text: str) -> list[notes.Note]:
    sig, lowered = signature(error_text), (error_text or "").lower()
    found = []
    for note in fix_notes():
        if (sig and sig in note.listed("signatures")) or any(
                pattern and pattern.lower() in lowered for pattern in note.listed("match")):
            found.append(note)
    return found


def _command(call: dict) -> str:
    args = call.get("args") or {}
    return str(args.get("command") or args.get("cmd") or "")


def _redact(text: str) -> str:
    try:
        from providers.configuration import redact_secrets
        return redact_secrets(text)
    except Exception:
        return text


def capture(calls: list[dict], project: str | None = None) -> list[str]:
    """Record fail→success shell pairs from one turn as fix notes. Returns created/updated paths."""
    shell = [(index, call) for index, call in enumerate(calls) if call.get("name") in SHELL_TOOLS]
    written, handled = [], set()
    for position, (index, failed) in enumerate(shell):
        if failed.get("success", True) or index in handled:
            continue
        bad, error = _command(failed), str(failed.get("result") or "")
        sig = signature(error)
        if not bad or not sig:
            continue
        for later_index, later in shell[position + 1:position + 7]:
            good = _command(later)
            if not later.get("success", True) or not good:
                continue
            between = []
            if good.strip() == bad.strip():
                between = [_command(call) for other, call in shell if index < other < later_index and call.get("success", True)]
                if not between:
                    break  # a plain retry fixed nothing we can teach
            elif difflib.SequenceMatcher(None, bad, good).ratio() < 0.45 and bad.split()[:1] != good.split()[:1]:
                continue
            handled.add(later_index)
            written.append(_save(sig, error, bad, good, between, project))
            break
    return [path for path in written if path]


def _save(sig: str, error: str, bad: str, good: str, between: list[str], project: str | None) -> str | None:
    key = key_lines(error, 2)
    for note in fix_notes():
        if sig in note.listed("signatures"):
            notes.update_meta(note.path, updated=notes.today(), verified=notes.today(),
                              seen=int(note.meta.get("seen") or 1) + 1)
            return note.rel
    headline = re.sub(r"(?:~|\.{0,2})?/[^\s'\"]+", "…", key[-1])[:70].strip(" :.-") or "shell error"
    title = notes.slug("Fix - " + headline)
    worked = "\n".join(between) + ("\n# then\n" if between else "") + good
    summary = (f"`{_redact(bad)[:90]}` failed ({headline}); "
               + (f"ran `{_redact(between[0])[:90]}` first, then it worked." if between else f"`{_redact(good)[:90]}` worked."))
    meta = {"type": "fix", "created": notes.today(), "updated": notes.today(), "verified": notes.today(),
            "origin": "auto", "signatures": [sig], "match": [], "tags": ["fix"], "summary": summary, "seen": 1}
    if project:
        meta["project"] = project
    body = (f"Up: [[Fixes]]\n\n## Error\n```\n{_redact(chr(10).join(key))[:600]}\n```\n\n"
            f"## Failed\n```\n{_redact(bad)[:400]}\n```\n\n## Worked\n```\n{_redact(worked)[:600]}\n```\n")
    rel = f"{FIX_DIR}/{title}.md"
    notes.write(rel, meta, body)
    ensure_moc()
    notes.add_link(config.vault() / FIX_MOC, "## Fixes", f"- [[{title}]] — {headline}")
    return rel


def ensure_moc() -> None:
    from . import layout
    layout.ensure_knowledge_moc()
    path = config.vault() / FIX_MOC
    if not path.is_file():
        notes.write(FIX_MOC, {"type": "moc", "tags": ["moc"]},
                    "Up: [[Knowledge]]\n\n# Fixes\n\nKnown errors and what fixed them. Matched automatically by "
                    "error signature (`signatures:`) or substring (`match:`).\n\n## Fixes\n")
        notes.add_link(config.vault() / layout.KNOWLEDGE_MOC, "## Notes", "- [[Fixes]] — known errors and their fixes")
