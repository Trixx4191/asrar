"""Lazy seeding from the user's old Obsidian vault: when a project gets its first MOC, copy only the
old-vault notes whose folder or file name matches that project. The old vault is never modified."""
from __future__ import annotations

import difflib
import re

from . import config, notes

MAX_FILES = 40
MAX_BYTES = 200_000


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def matches(entry_name: str, project: str) -> bool:
    entry, target = _key(entry_name.removesuffix(".md")), _key(project)
    if len(entry) < 3 or len(target) < 3:
        return False
    return entry in target or target in entry or difflib.SequenceMatcher(None, entry, target).ratio() >= 0.8


def import_for(project: str, moc_rel: str) -> list[str]:
    old = config.old_vault()
    if not old.is_dir() or old.resolve() == config.vault().resolve():
        return []
    sources = []
    for entry in sorted(old.iterdir()):
        if entry.name.startswith(".") or not matches(entry.name, project):
            continue
        sources += [entry] if entry.suffix == ".md" else sorted(entry.rglob("*.md"))
    folder = moc_rel.rsplit("/", 1)[0] + "/From old vault"
    imported = []
    for source in sources[:MAX_FILES]:
        try:
            size = source.stat().st_size
            if not 0 < size <= MAX_BYTES or any(part.startswith(".") for part in source.relative_to(old).parts):
                continue
            meta, body = notes.parse(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        relative = source.relative_to(old).as_posix()
        rel = f"{folder}/{notes.slug(source.stem)}.md"
        if (config.vault() / rel).exists():
            continue
        meta = {**meta, "type": meta.get("type") or "knowledge", "project": project, "source": f"old-vault/{relative}",
                "imported": notes.today(), "tags": sorted({*map(str, meta.get("tags") or []), "imported"})}
        notes.write(rel, meta, f"Up: [[{project}]]\n\n{body.strip()}")
        imported.append(rel)
    if imported:
        moc = config.vault() / moc_rel
        links = ", ".join(f"[[{rel.rsplit('/', 1)[1][:-3]}]]" for rel in imported)
        notes.add_link(moc, "## From old vault", f"- Imported {notes.today()} ({len(imported)} notes): {links}")
    return imported
