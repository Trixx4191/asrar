"""Say when the computer is short of memory, and which apps are using it.

When memory runs out on Linux, earlyoom or the kernel close processes, and
Chromium's tabs go first. A browser step then fails with "Target crashed",
which tells the user nothing. ``note()`` gives the reason in plain words, so
the agent can tell the user what to close.
"""
from __future__ import annotations

import os
from pathlib import Path

LOW_MB = 1500  # below this much available memory, tabs start getting closed

# Executable names, as /proc shows them, mapped to the names people know.
NAMES = {
    "firefox": "Firefox", "firefox-esr": "Firefox", "firefox-bin": "Firefox",
    "chromium": "Chromium", "chrome": "Google Chrome", "google-chrome": "Google Chrome",
    "brave": "Brave", "msedge": "Microsoft Edge", "opera": "Opera", "vivaldi-bin": "Vivaldi",
    "claude-desktop": "Claude", "claude": "Claude Code", "code": "VS Code", "codex": "Codex",
    "electron": "Electron apps (Asrār and others)", "plasmashell": "KDE desktop",
    "thunderbird": "Thunderbird", "slack": "Slack", "discord": "Discord", "Discord": "Discord",
}


def _meminfo(path: Path) -> dict[str, int]:
    """/proc/meminfo in MB."""
    info = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition(":")
        if value.strip():
            info[key] = int(value.split()[0]) // 1024
    return info


def _process_mb(folder: Path) -> int:
    """A process's share of memory (PSS) in MB, falling back to its resident size."""
    try:
        for line in (folder / "smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in (folder / "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def biggest_apps(proc: Path = Path("/proc"), count: int = 3) -> list[tuple[str, int]]:
    """The apps using the most memory, as (name, MB), biggest first. Processes
    of other users (whose executable can't be read) are left out."""
    totals: dict[str, int] = {}
    for folder in proc.iterdir():
        if not folder.name.isdigit():
            continue
        try:
            exe = os.path.basename(os.readlink(folder / "exe")).removesuffix(" (deleted)")
        except OSError:
            continue
        name = NAMES.get(exe, exe)
        totals[name] = totals.get(name, 0) + _process_mb(folder)
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return [(name, mb) for name, mb in ranked[:count] if mb >= 100]


def _size(mb: int) -> str:
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb} MB"


def note(proc: Path = Path("/proc"), low_mb: int = LOW_MB) -> str:
    """A sentence for the user when memory is short, else ""."""
    try:
        info = _meminfo(proc / "meminfo")
        available = info["MemAvailable"]
    except (OSError, KeyError, ValueError):
        return ""
    if available >= low_mb:
        return ""
    swap = info.get("SwapTotal", 0)
    swap_full = swap and info.get("SwapFree", 0) < swap * 0.1
    try:
        apps = biggest_apps(proc)
    except OSError:
        apps = []
    text = f" The computer has only {_size(available)} of memory free{' and its swap is full' if swap_full else ''}"
    if apps:
        listed = [f"{name} ({_size(mb)})" for name, mb in apps]
        joined = listed[0] if len(listed) == 1 else ", ".join(listed[:-1]) + " and " + listed[-1]
        text += f"; the apps using the most are {joined}"
    return text + ". Closing some apps or tabs will stop the system closing the browser."
