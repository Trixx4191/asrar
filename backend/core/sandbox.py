"""Bubblewrap sandbox for commands run by the agent.

Two profiles, matching the permission modes that use them:

* ``workspace-write``: the whole filesystem is mounted read-only except the
  workspace and /tmp, which stay writable.
* ``read-only``: everything is read-only; /tmp is a private, empty tmpfs.

Both get a private PID namespace (stopping the sandbox stops every process
in it), a new session (no terminal injection), and optionally no network.
bubblewrap uses unprivileged user namespaces; ``available()`` checks that
they work on this kernel before any mode relies on them.
"""

from __future__ import annotations

import functools
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

SANDBOX_HINT = (
    "This command ran in Asrār's sandbox: only the workspace and /tmp are writable"
)


@functools.lru_cache(maxsize=1)
def available() -> bool:
    executable = shutil.which("bwrap")
    if not executable:
        return False
    try:
        probe = subprocess.run(
            [executable, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
             "--unshare-pid", "--die-with-parent", "true"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


@dataclass(frozen=True)
class SandboxSpec:
    mode: str                      # "workspace-write" or "read-only"
    workspace: str
    network: bool = True
    extra_ro_binds: tuple[str, ...] = ()

    def key(self) -> tuple:
        return (self.mode, self.workspace, self.network, self.extra_ro_binds)


def wrap(argv: list[str], spec: SandboxSpec, cwd: str | None = None) -> list[str]:
    """Return ``argv`` wrapped in a bubblewrap invocation for ``spec``."""
    workspace = str(Path(spec.workspace).resolve())
    command = [
        shutil.which("bwrap") or "bwrap",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/dev/shm",
        "--unshare-pid",
        "--die-with-parent",
        "--new-session",
    ]
    if spec.mode == "workspace-write":
        temp = tempfile.gettempdir()
        command += ["--bind", temp, temp, "--bind", workspace, workspace]
    else:
        # A private /tmp hides the real one; re-expose a workspace that lives there.
        command += ["--tmpfs", "/tmp", "--ro-bind", workspace, workspace]
        for path in spec.extra_ro_binds:
            command += ["--ro-bind", path, path]
    if not spec.network:
        command += ["--unshare-net"]
    command += ["--chdir", str(cwd or workspace), "--", *argv]
    return command


def explain_failure(output: str, spec: SandboxSpec | None) -> str:
    """Add a hint when a sandboxed command failed on a blocked write."""
    if spec is None or not output:
        return ""
    lowered = output.lower()
    if "read-only file system" in lowered or "permission denied" in lowered:
        where = "nothing is writable" if spec.mode == "read-only" else "only the workspace and /tmp are writable"
        return (f"\n[Sandbox: {where}. If this command must write elsewhere, call run_command again "
                "with escalate=true to ask the user to run it outside the sandbox.]")
    if not spec.network and any(text in lowered for text in ("could not resolve", "network is unreachable", "temporary failure in name resolution")):
        return "\n[Sandbox: network access is disabled for commands in this mode.]"
    return ""
