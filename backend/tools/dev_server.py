"""Background dev servers the agent starts, waits for, reads logs from, and stops.

A server belongs to the chat that started it and stops when that chat's
session ends or Asrār shuts down. Output goes to a log file the agent reads
with the logs action.
"""
from __future__ import annotations

import asyncio
import os
import re
import signal
import socket
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

START_TIMEOUT = 90
LOG_TAIL = 8000


class DevServerError(RuntimeError):
    pass


@dataclass
class Server:
    name: str
    command: str
    cwd: str
    port: int | None
    process: asyncio.subprocess.Process
    log: Path
    started: float = field(default_factory=time.time)

    @property
    def url(self) -> str | None:
        return f"http://localhost:{self.port}" if self.port else None

    @property
    def running(self) -> bool:
        return self.process.returncode is None


_servers: dict[str, dict[str, Server]] = {}
_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):(\d{2,5})")


def _port_open(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


def _tail(path: Path, limit: int = LOG_TAIL) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    text = data[-limit:].decode(errors="replace")
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)


async def start(key: str, *, command: str, cwd: str, name: str | None = None, port: int | None = None,
                env: dict | None = None, wait: bool = True) -> str:
    if not command.strip():
        raise DevServerError("Give the command that starts the server, such as `npm run dev`.")
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", name or command.split()[0])[:40] or "server"
    servers = _servers.setdefault(key, {})
    existing = servers.get(name)
    if existing and existing.running:
        return f"{name} is already running" + (f" at {existing.url}" if existing.url else "") + ". Stop it first to restart."
    if port and _port_open(port):
        raise DevServerError(f"Port {port} is already in use. Pick another port or stop what is using it.")
    log = Path(tempfile.mkdtemp(prefix="asrar-server-")) / f"{name}.log"
    handle = open(log, "wb")
    try:
        process = await asyncio.create_subprocess_shell(
            command, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=handle, stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "BROWSER": "none", "FORCE_COLOR": "0", "PYTHONUNBUFFERED": "1", **(env or {}), **({"PORT": str(port)} if port else {})},
            start_new_session=os.name != "nt")
    finally:
        handle.close()
    server = Server(name=name, command=command, cwd=cwd, port=port, process=process, log=log)
    servers[name] = server
    if not wait:
        return f"Started {name} (pid {process.pid}). Logs: {log}"
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if not server.running:
            raise DevServerError(f"{name} exited with code {process.returncode} before it was ready.\n{_tail(log, 4000)}")
        if not server.port:
            match = _URL.search(_tail(log))
            if match:
                server.port = int(match.group(1))
        if server.port and _port_open(server.port):
            return f"{name} is ready at {server.url} (pid {process.pid}). Logs: {log}"
        await asyncio.sleep(0.5)
    return (f"{name} is still starting after {START_TIMEOUT}s"
            + (f"; nothing answers on port {server.port} yet" if server.port else "; no URL seen in its output")
            + f". Recent output:\n{_tail(log, 3000)}")


async def stop(key: str, name: str | None = None) -> str:
    servers = _servers.get(key, {})
    targets = [name] if name else list(servers)
    stopped = []
    for item in targets:
        server = servers.pop(item, None)
        if not server:
            continue
        if server.running:
            try:
                if os.name != "nt":
                    os.killpg(server.process.pid, signal.SIGTERM)
                else:
                    server.process.terminate()
                await asyncio.wait_for(server.process.wait(), 5)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    if os.name != "nt":
                        os.killpg(server.process.pid, signal.SIGKILL)
                    else:
                        server.process.kill()
                except ProcessLookupError:
                    pass
        stopped.append(item)
    return f"Stopped {', '.join(stopped)}." if stopped else "No server by that name is running."


def logs(key: str, name: str | None = None, search: str | None = None) -> str:
    servers = _servers.get(key, {})
    server = servers.get(name) if name else next(iter(servers.values()), None)
    if not server:
        raise DevServerError("No server by that name. Use list to see this chat's servers.")
    text = _tail(server.log, 40_000)
    if search:
        text = "\n".join(line for line in text.splitlines() if search.lower() in line.lower())
    state = "running" if server.running else f"exited ({server.process.returncode})"
    return f"{server.name} [{state}]\n" + (text[-LOG_TAIL:] or "(no output yet)")


def listing(key: str) -> str:
    servers = _servers.get(key, {})
    if not servers:
        return "No servers running for this chat."
    return "\n".join(f"{s.name}: {'running' if s.running else f'exited ({s.process.returncode})'}"
                     f"{' at ' + s.url if s.url else ''} — {s.command}" for s in servers.values())


async def stop_all(key: str | None = None) -> None:
    for name in [key] if key else list(_servers):
        await stop(name)
        _servers.pop(name, None)
