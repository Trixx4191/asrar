"""
Tool: Shell
Run shell commands asynchronously.
"""

import asyncio
import os
import signal
import subprocess
import shlex
from dataclasses import dataclass


@dataclass
class ShellResult:
    success: bool
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    blocked: bool = False
    error: str | None = None


def is_navigation_only(command: str) -> bool:
    """Recognize literal cd/pwd commands without executing shell expansions.

    Chained literal navigation is handled separately; other commands are
    passed through to the shell command runner.
    """
    if not isinstance(command, str) or any(char in command for char in "$`\n\r"):
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return False
    groups = [[]]
    for token in tokens:
        if token == "&&":
            groups.append([])
        else:
            groups[-1].append(token)
    for group in groups:
        if not group:
            return False
        if group == ["pwd"]:
            continue
        if group[0] != "cd":
            return False
        args = group[1:]
        if args and args[0] in {"-L", "-P"}:
            args = args[1:]
        if args and args[0] == "--":
            args = args[1:]
        if len(args) > 1 or any(arg in {";", "&", "|", "||", "<", ">", ">>", "(", ")"} for arg in args):
            return False
    return True


def _kill_group(proc) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def run(command: str, timeout: int = 30, override: bool = False, cwd: str | None = None,
              sandbox=None) -> ShellResult:
    """Run one shell command and return its actual result.

    ``cwd`` sets the working directory; ``sandbox`` (a core.sandbox.SandboxSpec)
    runs the command inside bubblewrap. A timeout kills the command's whole
    process group instead of leaving it running in the background.
    """
    proc = None
    try:
        if sandbox is not None:
            from core.sandbox import wrap
            proc = await asyncio.create_subprocess_exec(
                *wrap(["bash", "-c", command], sandbox, cwd),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
            )
        else:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL,
                cwd=cwd,
                start_new_session=True,
            )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)

        return ShellResult(
            success=proc.returncode == 0,
            stdout=stdout.decode("utf-8", errors="replace").strip(),
            stderr=stderr.decode("utf-8", errors="replace").strip(),
            returncode=proc.returncode,
        )

    except asyncio.TimeoutError:
        _kill_group(proc)
        return ShellResult(success=False, error=f"Command timed out after {timeout}s")
    except asyncio.CancelledError:
        if proc is not None and proc.returncode is None:
            _kill_group(proc)
        raise
    except Exception as e:
        return ShellResult(success=False, error=str(e))
