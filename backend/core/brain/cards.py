"""Project cards: how to run, test and build a project, detected from the repo itself and kept in
a generated block of the project's MOC. The card is refreshed only when build files change."""
from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

from . import config, layout, notes

MARKERS = ("package.json", "pyproject.toml", "requirements.txt", "setup.py", "Cargo.toml", "go.mod", "Makefile",
           ".git", "pom.xml", "build.gradle", "CMakeLists.txt", "main.py", "app.py", "index.html", "manage.py")
ENTRIES = ("main.py", "app.py", "manage.py", "server.py", "cli.py", "src/main.py", "src/index.ts", "src/index.js",
           "src/main.ts", "src/main.rs", "main.go", "index.js", "index.html")
IGNORED_DIRS = {"node_modules", "venv", ".venv", "env", "__pycache__", "dist", "build", "target", ".git", ".idea",
                ".vscode", ".pytest_cache", ".mypy_cache", "logs"}
SCRIPT_KEYS = ("dev", "start", "build", "test", "lint", "typecheck")


def is_project(root: Path) -> bool:
    try:
        root = root.resolve()
    except OSError:
        return False
    if root in {Path("/"), Path.home()} or str(root).startswith(("/tmp", "/var/tmp")) or config.vault() in (root, *root.parents):
        return False
    return any((root / marker).exists() for marker in MARKERS)


def project_mocs() -> list[notes.Note]:
    return [note for note in notes.all_notes()
            if note.rel.startswith("01 Projects/") and note.path.stem == note.path.parent.name]


def project_root(moc: notes.Note) -> Path | None:
    value = moc.meta.get("path")
    return Path(str(value)).expanduser() if value else None


def find_moc(workspace: str | None) -> notes.Note | None:
    """The MOC whose `path:` contains the workspace; the deepest path wins."""
    if not workspace:
        return None
    try:
        here = Path(workspace).resolve()
    except OSError:
        return None
    best, depth = None, -1
    for moc in project_mocs():
        root = project_root(moc)
        if root and (here == root or root in here.parents) and len(root.parts) > depth:
            best, depth = moc, len(root.parts)
    return best


def moc_for_note(note: notes.Note) -> notes.Note | None:
    parts = note.rel.split("/")
    if len(parts) >= 3 and parts[0] == "01 Projects":
        return notes.get(f"01 Projects/{parts[1]}/{parts[1]}.md")
    return None


def ensure(workspace: str | None) -> notes.Note | None:
    """The workspace's MOC — created (with old-vault notes imported) for a new project — with a fresh card."""
    if not workspace or not config.enabled():
        return None
    moc = find_moc(workspace)
    root = Path(workspace).resolve()
    if moc is None:
        if not is_project(root):
            return None
        moc = _create(root)
    root = project_root(moc) or root
    if root.is_dir():
        _refresh_card(moc, root)
    return notes.get(moc.rel)


def _create(root: Path) -> notes.Note:
    names = {moc.path.stem for moc in project_mocs()}
    name = notes.slug(root.name)
    if name in names:
        name = notes.slug(f"{root.parent.name} {root.name}")
    rel = f"01 Projects/{name}/{name}.md"
    notes.write(rel, {"type": "project", "status": "active", "path": str(root), "created": notes.today(),
                      "updated": notes.today(), "tags": ["project"], "summary": f"Project at {root}"},
                f"Up: [[00 Home]]\n\n# {name}\n\n## Notes\n\n## Decisions\n\n## Open tasks\n")
    notes.add_link(config.vault() / layout.HOME, "## Projects", f"- [[{name}]] — active — `{root}`")
    from . import oldvault
    oldvault.import_for(name, rel)
    return notes.get(rel)


def _signature(root: Path) -> str:
    parts = []
    for path in [root / marker for marker in MARKERS] + list(root.glob("*/package.json")) + [root / "tests"]:
        try:
            parts.append(f"{path.relative_to(root)}:{path.stat().st_mtime_ns}")
        except OSError:
            pass
    try:
        parts.append(",".join(sorted(entry.name for entry in root.iterdir())))
    except OSError:
        pass
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def _refresh_card(moc: notes.Note, root: Path) -> None:
    signature = _signature(root)
    if moc.meta.get("card_sig") == signature:
        return
    notes.replace_block(moc.path, "card", render(root, moc.path.stem), after_heading=f"# {moc.path.stem}")
    notes.update_meta(moc.path, card_sig=signature, updated=notes.today())


def _python(root: Path) -> str:
    for name in ("venv", ".venv", "env"):
        if (root / name / "bin" / "python").exists():
            return f"{name}/bin/python"
    return "python3"


def _python_tests(root: Path, python: str) -> str | None:
    tests = root / "tests"
    files = list(tests.glob("test_*.py")) if tests.is_dir() else list(root.glob("test_*.py"))
    if not files:
        return None
    venv = python.split("/")[0] if "/" in python else None
    declared = " ".join((root / name).read_text(errors="ignore") for name in ("requirements.txt", "pyproject.toml",
                                                                             "setup.cfg") if (root / name).is_file())
    has_pytest = (venv and list((root / venv).glob("lib/python*/site-packages/pytest"))) or "pytest" in declared
    if has_pytest:
        return f"`{python} -m pytest -q`"
    if not tests.is_dir():
        return f"`{python} -m unittest -q`"
    sibling = re.compile(r"^\s*from\s+(\w+)\s+import|^\s*import\s+(\w+)", re.M)
    local = any((tests / name).exists() or (tests / f"{name}.py").exists()
                for path in files[:20] for match in sibling.finditer(path.read_text(errors="ignore")[:3000])
                for name in filter(None, match.groups()) if name not in {"unittest", "sys", "os", "json"})
    if local and not (tests / "__init__.py").exists():
        return f"`cd tests && ../{python} -m unittest` (tests import siblings — run from tests/; pytest not installed)"
    return f"`{python} -m unittest discover -s tests` (pytest not installed)"


def _package_scripts(root: Path) -> list[str]:
    lines = []
    for package in [root / "package.json"] + sorted(root.glob("*/package.json")):
        try:
            scripts = json.loads(package.read_text()).get("scripts", {})
        except (OSError, ValueError):
            continue
        prefix = "" if package.parent == root else f"cd {package.parent.name} && "
        runner = "pnpm" if (package.parent / "pnpm-lock.yaml").exists() else "yarn" if (package.parent / "yarn.lock").exists() else "npm run"
        found = [f"`{prefix}{runner} {key}`" for key in SCRIPT_KEYS if key in scripts]
        if found:
            lines.append(f"{package.parent.relative_to(root) if package.parent != root else '.'}: " + ", ".join(found))
    return lines


def render(root: Path, name: str) -> str:
    python = _python(root)
    stack, run, test, build = [], [], [], []
    if any((root / marker).exists() for marker in ("pyproject.toml", "requirements.txt", "setup.py")) or list(root.glob("*.py")):
        stack.append("Python" + (f" ({python.split('/')[0]}/)" if "/" in python else ""))
        tests = _python_tests(root, python)
        if tests:
            test.append(tests)
        try:
            scripts = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {}).get("scripts", {})
            run += [f"`{key}`" for key in list(scripts)[:3]]
        except (OSError, tomllib.TOMLDecodeError):
            pass
    scripts = _package_scripts(root)
    if scripts:
        stack.append("Node")
        run += scripts
    if (root / "Cargo.toml").exists():
        stack.append("Rust")
        build.append("`cargo build`")
        test.append("`cargo test`")
    if (root / "go.mod").exists():
        stack.append("Go")
        build.append("`go build ./...`")
        test.append("`go test ./...`")
    if (root / "Makefile").exists():
        targets = re.findall(r"^([A-Za-z][\w-]*):", (root / "Makefile").read_text(errors="ignore"), re.M)
        if targets:
            build.append("make: " + ", ".join(f"`make {target}`" for target in dict.fromkeys(targets[:8])))
    entries = [entry for entry in ENTRIES if (root / entry).exists()]
    for entry in entries[:2]:
        if entry.endswith(".py"):
            run.append(f"`{python} {entry}`")
    try:
        layout_dirs = sorted(entry.name + "/" for entry in root.iterdir()
                             if entry.is_dir() and not entry.name.startswith(".") and entry.name not in IGNORED_DIRS)[:12]
    except OSError:
        layout_dirs = []
    git = "no"
    head = root / ".git" / "HEAD"
    if head.is_file():
        ref = head.read_text(errors="ignore").strip()
        git = "yes (branch " + (ref.rsplit("/", 1)[-1] if ref.startswith("ref:") else ref[:8]) + ")"
    traps = [fix for fix in notes.all_notes() if fix.kind == "fix" and str(fix.meta.get("project") or "") == name]
    rows = [
        f"**Card** · auto-generated {notes.today()} from the repo; edit outside this block",
        f"- Stack: {', '.join(stack) or 'unknown'}",
        f"- Run: {'; '.join(run) or '—'}",
        f"- Test: {'; '.join(test) or '— (no tests found)'}",
    ]
    if build:
        rows.append(f"- Build: {'; '.join(build)}")
    rows += [f"- Entry: {', '.join(entries) or '—'}", f"- Layout: {' '.join(layout_dirs) or '—'}", f"- Git: {git}"]
    if traps:
        rows.append("- Traps: " + ", ".join(f"[[{fix.title}]]" for fix in traps[:6]))
    return "\n".join(rows)
