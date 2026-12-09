"""Private folders for the signed-in account runtimes (Claude, Codex, Kimi, Muse).

Sign-ins must live in files only this user can read. The project folder can
sit on a drive (NTFS, exFAT, network shares) where chmod does nothing, and some
runtimes (Muse) then refuse to save credentials at all. So account folders live
in the user's data directory instead, and a folder from an older Asrār
version is copied over once so existing sign-ins keep working.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS = ("claude-code", "codex", "kimi-code", "muse-code")


def _data_root() -> Path:
    override = os.environ.get("ASRAR_ACCOUNTS_HOME")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Asrar" / "accounts"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Asrar" / "accounts"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    if not base.is_absolute():
        base = Path.home() / ".local" / "share"
    return base / "Asrar" / "accounts"


def default_home(name: str) -> Path:
    return _data_root() / name


def legacy_home(name: str) -> Path:
    return ROOT / "data" / name


def is_private(path: Path) -> bool:
    """Can this folder hold files only the owner reads?"""
    if os.name == "nt":
        return True
    probe = path / ".asrar-permission-probe"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe.write_text("")
        probe.chmod(0o600)
        return (probe.stat().st_mode & 0o077) == 0
    except OSError:
        return False
    finally:
        probe.unlink(missing_ok=True)


def _lock_down(path: Path) -> None:
    if os.name == "nt":
        return
    for directory, folders, files in os.walk(path):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        for name in files:
            full = os.path.join(directory, name)
            if os.path.islink(full):
                continue
            try:
                mode = os.stat(full).st_mode
                os.chmod(full, 0o700 if mode & 0o111 else 0o600)
            except OSError:
                pass


def prepare(home: Path, name: str) -> Path:
    """Create the account folder, moving in an older sign-in the first time."""
    home = Path(home)
    if home == default_home(name) and not home.exists():
        legacy = legacy_home(name)
        if legacy.is_dir() and any(legacy.iterdir()):
            home.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(legacy, home, symlinks=True)
            _lock_down(home)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        try:
            home.chmod(0o700)
        except OSError:
            pass
    return home
