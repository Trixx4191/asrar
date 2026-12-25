"""Asrār protecting itself, in every permission mode.

Full access runs tools without asking. The one exception is an action that
would damage Asrār's own install; it waits for the user's "Allow once":

* git commands that throw away uncommitted work or rewrite history in
  Asrār's own repository (reset --hard, clean -f, checkout/restore of files,
  stash drop/clear, branch -D, push --force, filter-branch, ...);
* deleting Asrār's folder (or a folder containing it), a folder or top-level
  file its repository tracks, its .git, data, config or venv, its .env files,
  or its sign-in and settings folders;
* overwriting its .env, or anything in its data or .git folders.

The same commands in any other folder, and every other action, are untouched.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

from core import workspace

ROOT = Path(__file__).resolve().parents[2]

_SEPARATORS = {";", "&&", "||", "|", "&", "|&", ";;", "(", ")"}
_OVERWRITE = {">", ">|", "&>"}
_REDIRECT = {">>", "&>>", "<", "<<", "<<<", "<>", ">&", "<&"}
_WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "exec", "nohup", "time", "nice"}
_SHELLS = {"bash", "sh", "zsh", "dash"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GLOB = re.compile(r"[*?\[]")
_PATCH_FILE = re.compile(r"^\*\*\* (Add|Delete) File: (.+)$", re.MULTILINE)
_SPECIAL = {
    ".git": "Asrār's git history",
    "data": "Asrār's chat history and data",
    "config": "Asrār's settings",
    "venv": "Asrār's Python environment",
    ".venv": "Asrār's Python environment",
}
_REPO = "Asrār's own repository"


def check(name: str, args: dict, cwd: str | os.PathLike | None = None) -> str | None:
    """Why this tool call would damage Asrār itself, or None when it would not.

    ``cwd`` is where a command starts (the chat's shell directory); relative
    paths resolve against it, defaulting to the workspace."""
    base = Path(cwd) if cwd else workspace.current()
    try:
        if name == "run_command":
            found = _command(str(args.get("command") or ""), base)
        elif name == "write_file":
            found = _overwrite(_path(str(args.get("path") or ""), base)) if args.get("path") else None
        elif name == "apply_patch":
            found = _patch(str(args.get("patch") or args.get("input") or ""), base)
        else:
            found = None
    except Exception:  # the guard must never break a tool call
        return None
    return f"This would {found}." if found else None


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _root() -> Path:
    return _real(ROOT)


def _settings_dir() -> Path:
    return _real(Path(os.environ.get("ASRAR_HOME") or Path.home() / ".asrar").expanduser())


def _accounts_dir() -> Path | None:
    try:
        from core import account_home
        return _real(account_home._data_root())
    except Exception:
        return None


def _inside(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def _path(token: str, cwd: Path) -> Path:
    candidate = Path(os.path.expanduser(os.path.expandvars(token)))
    return _real(candidate if candidate.is_absolute() else cwd / candidate)


# ── commands ──────────────────────────────────────────────────

def _command(command: str, cwd: Path, depth: int = 0) -> str | None:
    text = command.replace("\n", " ; ")
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes: a rough split still finds the words
        tokens = text.split()
    segment: list[str] = []
    for token in [*tokens, ";"]:
        if token not in _SEPARATORS:
            segment.append(token)
            continue
        cwd, found = _segment(segment, cwd, depth)
        if found:
            return found
        segment = []
    return None


def _segment(tokens: list[str], cwd: Path, depth: int) -> tuple[Path, str | None]:
    words, index = [], 0
    while index < len(tokens):
        token = tokens[index]
        if token in _OVERWRITE and index + 1 < len(tokens):
            found = _overwrite(_path(tokens[index + 1], cwd))
            if found:
                return cwd, found
            index += 2
        elif token in _REDIRECT:
            index += 2
        else:
            words.append(token)
            index += 1
    while words and (_ASSIGNMENT.match(words[0]) or os.path.basename(words[0]) in _WRAPPERS):
        word = os.path.basename(words.pop(0))
        if word in {"sudo", "doas", "env", "nice"}:
            while words and words[0].startswith("-"):
                words.pop(0)
    if not words:
        return cwd, None
    name, args = os.path.basename(words[0]), words[1:]
    if name in {"cd", "pushd"}:
        target = next((arg for arg in args if not arg.startswith("-")), "~")
        return (cwd if target == "-" else _path(target, cwd)), None
    if name in _SHELLS and "-c" in args and depth < 3:
        script = args[args.index("-c") + 1:]
        return cwd, (_command(script[0], cwd, depth + 1) if script else None)
    if name == "git":
        return cwd, _git(args, cwd)
    if name in {"rm", "rmdir", "unlink", "shred"}:
        return cwd, _delete_args(args, cwd)
    if name == "find" and "-delete" in args:
        roots = []
        for arg in args:
            if arg.startswith("-") or arg in {"(", "!"}:
                break
            roots.append(arg)
        for root in roots or ["."]:
            found = _deletion(_path(root, cwd), contents=True)
            if found:
                return cwd, found
    return cwd, None


def _delete_args(args: list[str], cwd: Path) -> str | None:
    paths, ended = [], False
    for arg in args:
        if not ended and arg == "--":
            ended = True
        elif not ended and arg.startswith("-") and arg != "-":
            continue
        else:
            paths.append(arg)
    for token in paths:
        parts = token.split("/")
        glob = next((i for i, part in enumerate(parts) if _GLOB.search(part)), None)
        if glob is not None and glob == len(parts) - 1 and parts[glob] in {"*", ".*", "*.*"}:
            folder = "/".join(parts[:glob]) or ("/" if token.startswith("/") else ".")
            found = _deletion(_path(folder, cwd), contents=True)  # everything in that folder
        else:
            found = _deletion(_path(token, cwd))
        if found:
            return found
    return None


# ── git ───────────────────────────────────────────────────────

def _git(args: list[str], cwd: Path) -> str | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        option = args[index]
        if option == "-C" and index + 1 < len(args):
            cwd = _path(args[index + 1], cwd)
            index += 2
        elif option in {"-c", "--git-dir", "--work-tree", "--namespace"} and index + 1 < len(args):
            index += 2
        else:
            index += 1
    if index >= len(args) or _repository(cwd) != _root():
        return None
    return _git_danger(args[index], args[index + 1:])


def _repository(cwd: Path) -> Path | None:
    for folder in (cwd, *cwd.parents):
        if (folder / ".git").exists():
            return _real(folder)
    return None


def _git_danger(sub: str, rest: list[str]) -> str | None:
    flags = set(rest)
    short = "".join(arg[1:] for arg in rest if arg.startswith("-") and not arg.startswith("--"))
    discard = f"throw away uncommitted changes in {_REPO}"
    if sub == "reset" and "--hard" in flags:
        return discard
    if sub == "clean" and ("f" in short or "--force" in flags) and not ("n" in short or "--dry-run" in flags):
        return f"delete untracked files (such as .env and data) in {_REPO}"
    if sub == "checkout" and ("f" in short or "--force" in flags or "." in flags
                              or ("--" in rest and rest.index("--") < len(rest) - 1)):
        return discard
    if sub == "restore":
        staged = "--staged" in flags or "S" in short
        worktree = "--worktree" in flags or "W" in short
        if worktree or not staged:
            return discard
    if sub == "switch" and ("f" in short or "--force" in flags or "--discard-changes" in flags):
        return discard
    if sub == "stash" and rest[:1] in (["drop"], ["clear"]):
        return f"delete stashed work in {_REPO}"
    if sub == "branch" and ("D" in short or (("d" in short or "--delete" in flags)
                                             and ("f" in short or "--force" in flags))):
        return f"delete a branch of {_REPO} even if it is not merged"
    if sub == "push":
        refspecs = [arg for arg in rest if not arg.startswith("-")]
        if ("f" in short or "d" in short or "--delete" in flags or "--mirror" in flags
                or any(arg.startswith("--force") for arg in rest)
                or any(ref.startswith("+") or (ref.startswith(":") and len(ref) > 1) for ref in refspecs)):
            return "overwrite or delete Asrār's history on the remote"
    if sub in {"filter-branch", "filter-repo"}:
        return "rewrite the history of Asrār's own repository"
    if sub == "reflog" and rest[:1] in (["expire"], ["delete"]):
        return f"delete the recovery history of {_REPO}"
    if sub == "update-ref" and "-d" in flags:
        return f"delete a branch of {_REPO}"
    if sub == "rm" and ("f" in short or "--force" in flags) and "--cached" not in flags:
        return f"delete files with uncommitted changes in {_REPO}"
    return None


# ── deleting and overwriting files ────────────────────────────

def _deletion(target: Path, contents: bool = False) -> str | None:
    """What deleting ``target`` (or, with ``contents``, everything in it) would destroy."""
    root = _root()
    if _inside(root, target):
        return "delete Asrār's own folder"
    for folder in (_settings_dir(), _accounts_dir()):
        if folder and (_inside(folder, target) or _inside(target, folder)):
            return "delete Asrār's sign-ins or settings"
    if not _inside(target, root):
        return None
    relative = target.relative_to(root)
    if relative.parts[0] in _SPECIAL:
        return f"delete {_SPECIAL[relative.parts[0]]}"
    if target.name.startswith(".env"):
        return "delete Asrār's API keys (.env)"
    if len(relative.parts) == 1 or contents or target.is_dir():
        tracked = _tracked(root, relative)
        if tracked or (tracked is None and len(relative.parts) == 1):
            return "delete part of Asrār's code"
    return None


def _tracked(root: Path, relative: Path) -> bool | None:
    """Whether Asrār's repository tracks this path or anything under it; None if git can't say."""
    try:
        result = subprocess.run(["git", "-C", str(root), "ls-files", "--", str(relative)],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(result.stdout.strip()) if result.returncode == 0 else None


def _overwrite(target: Path) -> str | None:
    root = _root()
    accounts = _accounts_dir()
    if accounts and _inside(target, accounts):
        return "overwrite Asrār's sign-ins"
    if not _inside(target, root) or target == root:
        return None
    first = target.relative_to(root).parts[0]
    if first in {".git", "data"}:
        return f"overwrite {_SPECIAL[first]}"
    if target.name.startswith(".env") and target.exists():
        return "overwrite Asrār's API keys (.env)"
    return None


def _patch(text: str, cwd: Path) -> str | None:
    for action, path in _PATCH_FILE.findall(text):
        target = _path(path.strip(), cwd)
        found = _deletion(target) if action == "Delete" else _overwrite(target)
        if found:
            return found
    return None
