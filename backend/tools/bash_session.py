"""Persistent bash sessions for the agent's run_command tool.

One bash process per conversation (and sandbox profile) keeps the working
directory, exported variables and functions between commands, like a
terminal. Each command:

* is passed through a quoted heredoc and ``eval``, so a syntax error is
  reported instead of leaving the shell waiting for more input;
* reads stdin from /dev/null, so interactive programs exit instead of hanging;
* has stderr merged into stdout, in order;
* ends with a random sentinel line carrying the exit status and $PWD.

A timeout kills the whole process group and starts a fresh shell in the last
known directory. Variables whose names look like credentials (KEY, SECRET,
TOKEN, PASSWORD) are not passed to the shell unless ASRAR_SHELL_KEEP_SECRETS=1.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MAX_CAPTURE_BYTES = 8_000_000
MAX_SESSIONS = 16
IDLE_SECONDS = 1800
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL", re.IGNORECASE)


def shell_env() -> dict[str, str]:
    keep = os.getenv("ASRAR_SHELL_KEEP_SECRETS", "") == "1"
    env = {name: value for name, value in os.environ.items() if keep or not _SECRET_NAME.search(name)}
    env.update({
        "PAGER": "cat", "GIT_PAGER": "cat", "MANPAGER": "cat", "SYSTEMD_PAGER": "",
        "TERM": "dumb", "NO_COLOR": "1", "CLICOLOR": "0", "PYTHONUNBUFFERED": "1",
        "GIT_TERMINAL_PROMPT": "0", "PIP_NO_INPUT": "1", "DEBIAN_FRONTEND": "noninteractive",
    })
    return env


def clean_output(data: bytes) -> str:
    """Decode output, drop colour codes and collapse carriage-return redraws."""
    text = _ANSI.sub("", data.decode("utf-8", errors="replace")).replace("\r\n", "\n")
    if "\r" in text:
        text = "\n".join(line.rsplit("\r", 1)[-1] for line in text.split("\n"))
    return text


@dataclass
class CommandResult:
    output: str
    exit_code: int | None
    cwd: str
    timed_out: bool = False
    restarted: bool = False   # the shell had exited or was replaced before this command
    shell_exited: bool = False


class BashSession:
    def __init__(self, cwd: str, wrapper: Callable[[list[str], str], list[str]] | None = None):
        self.cwd = cwd
        self.home = cwd
        self.wrapper = wrapper
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self.started_once = False

    async def _start(self) -> None:
        if not Path(self.cwd).is_dir():
            self.cwd = self.home if Path(self.home).is_dir() else os.getcwd()
        argv = ["bash", "--noprofile", "--norc"]
        if self.wrapper:
            argv = self.wrapper(argv, self.cwd)
        self.proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, cwd=self.cwd, env=shell_env(),
            start_new_session=True,
        )

    async def _kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None or proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass

    async def close(self) -> None:
        async with self.lock:
            await self._kill()

    async def run(self, command: str, timeout: float) -> CommandResult:
        async with self.lock:
            self.last_used = time.monotonic()
            restarted = False
            if self.proc is None or self.proc.returncode is not None:
                restarted = self.started_once
                await self._start()
                self.started_once = True
            marker = uuid.uuid4().hex
            delimiter = f"__ASRAR_EOF_{marker}__"
            script = (
                f"eval \"$(cat <<'{delimiter}'\n{command}\n{delimiter}\n)\" < /dev/null 2>&1\n"
                f"__asrar_status=$?\n"
                f"printf '\\n__ASRAR_DONE_{marker}__ %s %s\\n' \"$__asrar_status\" \"$PWD\"\n"
            )
            done = re.compile(rb"\n__ASRAR_DONE_" + marker.encode() + rb"__ (\d+) ([^\n]*)\n")
            proc = self.proc
            buffer = bytearray()
            dropped = 0
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(1.0, float(timeout))
            try:
                proc.stdin.write(script.encode())
                await proc.stdin.drain()
                while True:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=remaining)
                    if not chunk:
                        code = await proc.wait()
                        self.proc = None
                        return CommandResult(clean_output(bytes(buffer)), code, self.cwd,
                                             restarted=restarted, shell_exited=True)
                    buffer += chunk
                    match = done.search(buffer, max(0, len(buffer) - len(chunk) - 300))
                    if match:
                        self.cwd = match.group(2).decode("utf-8", errors="replace") or self.cwd
                        output = clean_output(bytes(buffer[:match.start()]))
                        if dropped:
                            output = f"[{dropped:,} bytes of earlier output dropped]\n" + output
                        return CommandResult(output, int(match.group(1)), self.cwd, restarted=restarted)
                    if len(buffer) > MAX_CAPTURE_BYTES:
                        excess = len(buffer) - MAX_CAPTURE_BYTES // 2
                        dropped += excess
                        del buffer[:excess]
            except asyncio.TimeoutError:
                await self._kill()
                output = clean_output(bytes(buffer))
                return CommandResult(output, None, self.cwd, timed_out=True, restarted=restarted)
            except asyncio.CancelledError:
                await self._kill()
                raise
            except (BrokenPipeError, ConnectionResetError):
                await self._kill()
                return CommandResult(clean_output(bytes(buffer)), None, self.cwd,
                                     restarted=restarted, shell_exited=True)


_sessions: OrderedDict[tuple, BashSession] = OrderedDict()


async def get_session(key: tuple, cwd: str, wrapper=None) -> BashSession:
    """Session for ``key``, creating it (and evicting idle ones) when needed."""
    now = time.monotonic()
    for old_key, session in list(_sessions.items()):
        if old_key != key and now - session.last_used > IDLE_SECONDS and not session.lock.locked():
            _sessions.pop(old_key, None)
            await session.close()
    session = _sessions.get(key)
    if session is None:
        session = BashSession(cwd, wrapper)
        _sessions[key] = session
        for old_key in list(_sessions)[:max(0, len(_sessions) - MAX_SESSIONS)]:
            oldest = _sessions[old_key]
            if old_key != key and not oldest.lock.locked():
                _sessions.pop(old_key)
                await oldest.close()
    _sessions.move_to_end(key)
    return session


def cwd_for(owner: str, workspace: str) -> str | None:
    """The directory of the most recently used shell for this chat and workspace."""
    for key in reversed(_sessions):
        if key[0] == owner and key[1] == workspace:
            return _sessions[key].cwd
    return None


async def close_sessions(conversation_id: str | None = None) -> None:
    for key in list(_sessions):
        if conversation_id is None or key[0] == conversation_id:
            session = _sessions.pop(key)
            await session.close()
