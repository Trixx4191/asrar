"""Workspace checkpoints in a shadow git repository, for undoing agent turns.

Before the first tool in a turn that can change files (a write or a command),
the engine snapshots the workspace into a private git repository under
``data/checkpoints/<hash of workspace path>``. The workspace's own .git, if
any, is never read or written: the shadow repository uses its own GIT_DIR
with the workspace as its work tree, and only git plumbing commands (no
hooks, no user or system git config).

Restoring a checkpoint first snapshots the current state (so the restore can
itself be undone), deletes files created since the checkpoint, and checks
out the checkpoint's version of every tracked file. Ignored paths
(.gitignore plus the defaults below) are neither saved nor restored.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from core import memory

ROOT = Path(__file__).resolve().parents[2]
STORE_DIR = ROOT / "data" / "checkpoints"
SNAPSHOT_TIMEOUT = 45
DEFAULT_EXCLUDES = """\
# Asrār checkpoint defaults: dependencies, caches and build output
node_modules/
.venv/
venv/
env/
__pycache__/
*.pyc
.mypy_cache/
.pytest_cache/
.ruff_cache/
.next/
.nuxt/
dist/
build/
target/
.gradle/
.cache/
*.log
.DS_Store
*.sqlite
*.sqlite3
*.db
*.gguf
*.safetensors
"""
_locks: dict[str, threading.Lock] = {}
_too_large: set[str] = set()


class CheckpointError(RuntimeError):
    pass


# Label of the snapshot taken just before a restore; restoring it undoes that restore.
SAFETY_LABEL = "Before restoring checkpoint {id}"
_SAFETY_LABEL_RE = re.compile(r"^Before restoring checkpoint (\d+)$")


def enabled() -> bool:
    return os.getenv("ASRAR_CHECKPOINTS", "1") != "0"


def _repo(workspace: str) -> Path:
    digest = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()[:16]
    return STORE_DIR / digest


def _env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Asrar", "GIT_AUTHOR_EMAIL": "checkpoints@asrar.local",
        "GIT_COMMITTER_NAME": "Asrar", "GIT_COMMITTER_EMAIL": "checkpoints@asrar.local",
        "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
    })
    return env


def _git(repo: Path, workspace: str, *args: str, timeout: float = SNAPSHOT_TIMEOUT, check: bool = True) -> str:
    result = subprocess.run(
        ["git", f"--git-dir={repo}", f"--work-tree={workspace}", "-c", "core.autocrlf=false",
         "-c", "core.quotepath=false", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", *args],
        cwd=workspace, env=_env(), capture_output=True, text=True, timeout=timeout,
    )
    if check and result.returncode != 0:
        raise CheckpointError((result.stderr or result.stdout).strip()[:500] or f"git {args[0]} failed")
    return result.stdout


def _ensure_repo(workspace: str) -> Path:
    repo = _repo(workspace)
    if not (repo / "HEAD").exists():
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--quiet", "--bare", str(repo)], env=_env(),
                       capture_output=True, timeout=30, check=True)
        (repo / "info").mkdir(exist_ok=True)
        (repo / "info" / "exclude").write_text(DEFAULT_EXCLUDES)
        (repo / "asrar-workspace").write_text(str(Path(workspace).resolve()) + "\n")
    return repo


def _lock(workspace: str) -> threading.Lock:
    return _locks.setdefault(str(Path(workspace).resolve()), threading.Lock())


def suitable(workspace: str) -> bool:
    """Refuse to snapshot whole home or system directories."""
    path = Path(workspace).resolve()
    if not path.is_dir() or str(path) in _too_large:
        return False
    return path not in {Path("/"), Path.home(), Path.home().parent} and len(path.parts) > 2


def _commit(workspace: str, label: str) -> str:
    repo = _ensure_repo(workspace)
    _git(repo, workspace, "add", "--all", "--ignore-errors", "--", ".", check=False)
    tree = _git(repo, workspace, "write-tree").strip()
    parent = _git(repo, workspace, "rev-parse", "--verify", "--quiet", "HEAD", check=False).strip()
    if parent and _git(repo, workspace, "rev-parse", f"{parent}^{{tree}}").strip() == tree:
        return parent
    args = ["commit-tree", tree, "-m", label[:200] or "checkpoint"]
    if parent:
        args[2:2] = ["-p", parent]
    commit = _git(repo, workspace, *args).strip()
    _git(repo, workspace, "update-ref", "HEAD", commit)
    return commit


@dataclass
class Checkpoint:
    id: int
    conversation_id: str
    workspace: str
    commit: str
    label: str
    user_message_id: int | None
    created_at: str
    restored_at: str | None = None


def snapshot(conversation_id: str, workspace: str, label: str, user_message_id: int | None = None) -> Checkpoint | None:
    """Save the workspace state; None when disabled, unsuitable or too slow."""
    if not enabled() or not suitable(workspace):
        return None
    workspace = str(Path(workspace).resolve())
    started = time.monotonic()
    try:
        with _lock(workspace):
            commit = _commit(workspace, label)
    except subprocess.TimeoutExpired:
        _too_large.add(workspace)
        return None
    except (CheckpointError, OSError, subprocess.SubprocessError):
        return None
    checkpoint_id = memory.add_checkpoint(conversation_id, workspace, commit, label, user_message_id)
    record = memory.get_checkpoint(checkpoint_id)
    if time.monotonic() - started > SNAPSHOT_TIMEOUT * 0.8:
        _too_large.add(workspace)  # close to the limit: skip future snapshots
    return Checkpoint(**record) if record else None


def changed_files(checkpoint: dict) -> list[str]:
    """Files that differ between a checkpoint and the current workspace."""
    workspace = checkpoint["workspace"]
    repo = _repo(workspace)
    if not repo.exists():
        return []
    with _lock(workspace):
        current = _commit(workspace, "status check")
        output = _git(repo, workspace, "diff", "--name-status", "--no-renames", checkpoint["commit"], current)
    return [line.replace("\t", " ") for line in output.splitlines() if line.strip()]


def restore(checkpoint: dict) -> dict:
    """Put the workspace back to ``checkpoint``; returns what changed."""
    workspace = checkpoint["workspace"]
    repo = _repo(workspace)
    if not repo.exists():
        raise CheckpointError("The checkpoint store for this workspace is missing.")
    with _lock(workspace):
        safety = _commit(workspace, f"before restoring checkpoint {checkpoint['id']}")
        target = checkpoint["commit"]
        added = [line for line in _git(repo, workspace, "diff", "--name-only", "--no-renames",
                                       "--diff-filter=A", target, safety).splitlines() if line]
        changed = [line for line in _git(repo, workspace, "diff", "--name-only", "--no-renames",
                                         "--diff-filter=MDT", target, safety).splitlines() if line]
        root = Path(workspace)
        for relative in added:
            path = root / relative
            if path.is_file() or path.is_symlink():
                path.unlink()
                parent = path.parent
                while parent != root and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
        for start in range(0, len(changed), 200):
            _git(repo, workspace, "checkout", target, "--", *changed[start:start + 200])
        # HEAD stays on the safety snapshot, so every checkpoint stays reachable.
        _git(repo, workspace, "read-tree", target)
    safety_id = memory.add_checkpoint(checkpoint["conversation_id"], workspace, safety,
                                      SAFETY_LABEL.format(id=checkpoint["id"]), None)
    memory.mark_checkpoint_restored(checkpoint["id"])
    # Restoring a pre-restore snapshot undoes that restore: its checkpoint can be restored (or undone) again.
    undone = _SAFETY_LABEL_RE.match(checkpoint.get("label") or "") if checkpoint.get("user_message_id") is None else None
    if undone:
        memory.clear_checkpoint_restored(int(undone.group(1)))
    return {"restored": checkpoint["id"], "removed": added, "reverted": changed, "undo_checkpoint": safety_id,
            "undid_restore_of": int(undone.group(1)) if undone else None}
