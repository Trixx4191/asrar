"""The folder a task works in.

Every API-runtime task runs inside one workspace: relative tool paths resolve
against it, commands start in it, and permission modes use it as the
writable root. The value is per task (a context variable), so concurrent
conversations never share it through process-global state such as
``os.chdir``.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_current: ContextVar[Path | None] = ContextVar("asrar_workspace", default=None)


def current() -> Path:
    """The active task's workspace, or the process directory outside a task."""
    return _current.get() or Path.cwd()


def active() -> bool:
    return _current.get() is not None


@contextmanager
def scope(path: str | os.PathLike | None):
    """Run a block with ``path`` as the workspace (None keeps the current one)."""
    if path is None:
        yield current()
        return
    root = Path(path).expanduser().resolve()
    token = _current.set(root)
    try:
        yield root
    finally:
        _current.reset(token)


def resolve(path: str | os.PathLike | None, default: str = ".") -> Path:
    """Absolute path for a tool argument; relative paths start at the workspace."""
    raw = os.path.expanduser(str(path if path not in (None, "") else default))
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = current() / candidate
    return Path(os.path.normpath(candidate))


def is_inside(path: str | os.PathLike, root: str | os.PathLike | None = None) -> bool:
    """True when ``path`` (after resolving symlinks) is ``root`` or below it."""
    base = Path(root).resolve() if root is not None else current().resolve()
    try:
        Path(path).resolve().relative_to(base)
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def display(path: str | os.PathLike) -> str:
    """Workspace-relative text for messages, absolute outside the workspace."""
    resolved = Path(path)
    try:
        relative = resolved.relative_to(current())
        return str(relative) if str(relative) != "." else "."
    except ValueError:
        return str(resolved)
