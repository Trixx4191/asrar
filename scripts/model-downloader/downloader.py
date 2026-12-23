#!/usr/bin/env python3
"""Download the models listed in models.json from Hugging Face, resumably and safely.

It needs only Python 3.8 or newer and Python's built-in modules: there's nothing to pip install and no
virtual environment. download-models.ps1 (started by START-HERE.cmd) runs it for you. To run it yourself:

    python downloader.py --dest E:\\AI-Models --models models.json

What it handles:
  * checks every repo and file first, shows the total size and asks before downloading
  * checks free disk space and refuses to start if the drive is too small
  * downloads several files at once; each file resumes where it stopped, even after a reboot or power cut
  * retries network problems by itself (for hours if needed), waiting longer each time, and obeys rate limits
  * checks every file against the SHA-256 checksum Hugging Face publishes for it
  * stops cleanly, keeping progress, if the drive fills up or disconnects or a download limit is reached
  * keeps Windows awake while it runs, and writes a log in <dest>\\_logs
"""
from __future__ import annotations

import argparse
import atexit
import collections
import errno
import fnmatch
import hashlib
import http.client
import json
import logging
import os
import queue
import re
import shutil
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

KIT_VERSION = "1.0"
USER_AGENT = "model-download-kit/" + KIT_VERSION
WINDOWS = os.name == "nt"
GB = 1000 ** 3
MB = 1000 ** 2
CHUNK = 1024 * 1024
SYNC_EVERY = 64 * MB  # how often a download's progress is made power-cut safe
CONNECT_TIMEOUT = 20.0
MANIFEST = ".download-manifest.json"
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

EXIT_OK = 0
EXIT_SOME_FAILED = 1
EXIT_SETUP = 2
EXIT_NO_SPACE = 3
EXIT_NETWORK = 4
EXIT_LIMIT = 5
EXIT_DRIVE = 6
EXIT_STOPPED = 130

log = logging.getLogger("downloader")


# ----------------------------------------------------------------------------------------------------------------
# Problems
# ----------------------------------------------------------------------------------------------------------------

class SetupError(Exception):
    """models.json or the destination needs fixing before anything can start."""


class StopAll(Exception):
    """A problem that affects every download: drive full or gone, download limit, certificates, proxy login."""

    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


class FileFailed(Exception):
    """This file can't be downloaded and trying again won't help."""


class BadToken(Exception):
    """Hugging Face rejected the token."""


class Retry(Exception):
    """A temporary problem: try again, after `wait` seconds if the server said how long."""

    def __init__(self, message: str, wait: float | None = None):
        super().__init__(message)
        self.wait = wait


class Stopped(Exception):
    """Ctrl+C was pressed, or another download hit a problem that stops everything."""


def network_help(endpoint: str, detail: str) -> str:
    python_exe = getattr(sys, "_base_executable", None) or sys.executable
    host = urllib.parse.urlsplit(endpoint).hostname or endpoint
    return (
        f"Python can't reach {host} ({detail}).\n"
        "Things to check:\n"
        "  * Does the internet work in your browser? If a VPN is on, try with it off.\n"
        "  * A firewall or antivirus may be blocking Python. Allow this program to use the internet:\n"
        f"      {python_exe}\n"
        "  * At work or school you may need a proxy: run START-HERE.cmd -Proxy http://proxy-address:port\n"
        "  * If huggingface.co is blocked where you are, run START-HERE.cmd -HfEndpoint https://hf-mirror.com"
    )


def certificate_help(detail: str) -> str:
    return (
        f"Python couldn't verify the secure connection ({detail}). Usually it's one of these:\n"
        "  * The PC's date or time is wrong. Fix it in Settings > Time & language, then run again.\n"
        "  * Windows hasn't fetched a root certificate yet. Open https://huggingface.co once in Edge, then run again.\n"
        "  * A company network or antivirus inspects HTTPS. Python already trusts the Windows certificate store,\n"
        "    so ask IT to install their certificate in Windows, or turn off HTTPS scanning in the antivirus."
    )


def http_problem(exc: urllib.error.HTTPError, what: str, repo: str, has_token: bool) -> Exception:
    """Turn an HTTP error from Hugging Face into Retry, BadToken, FileFailed or StopAll."""
    headers = exc.headers
    error_code = (headers.get("X-Error-Code") if headers else None) or ""
    detail = (headers.get("X-Error-Message") if headers else None) or ""
    if not detail:
        try:
            body = exc.read(4000).decode("utf-8", "replace")
            detail = str(json.loads(body).get("error", "")) if body.lstrip().startswith("{") else ""
        except Exception:
            detail = ""
    try:
        exc.close()
    except Exception:
        pass
    code = exc.code
    if code == 402 or error_code == "EgressLimitReached":
        return StopAll(
            "Hugging Face says the download allowance is used up for now"
            + (f": {detail}" if detail else " (HTTP 402).")
            + "\nEverything downloaded so far is kept. Run START-HERE.cmd again later to continue"
            + ("." if has_token else ", or run it again and paste a free Hugging Face token when it asks."),
            EXIT_LIMIT,
        )
    if code == 407:
        return StopAll("The proxy needs a login. Run START-HERE.cmd -Proxy http://user:password@proxy:port", EXIT_NETWORK)
    if code == 429:
        return Retry("Hugging Face asked us to slow down", wait=wait_hint(headers) or 60.0)
    if code == 408 or code >= 500:
        return Retry(f"Hugging Face had a server problem (HTTP {code})", wait=wait_hint(headers))
    if error_code == "GatedRepo" or (code == 403 and "gated" in detail.lower()):
        return FileFailed(
            f"{repo} asks you to accept its terms first: open https://huggingface.co/{repo} in a browser, "
            "log in, accept, then run again and paste your token when it asks."
        )
    if code == 401 and has_token and error_code != "RepoNotFound":
        return BadToken("Hugging Face rejected the token")
    if error_code == "RepoNotFound" or code == 401:
        return FileFailed(f"{repo} wasn't found. It may have been deleted, renamed or made private.")
    if error_code in ("EntryNotFound", "RevisionNotFound") or code in (404, 410):
        return FileFailed(f"{what} isn't on Hugging Face any more (it may have been removed or renamed).")
    if code == 403:
        return FileFailed(f"Hugging Face refused access to {what}" + (f": {detail}" if detail else " (HTTP 403)."))
    return FileFailed(f"HTTP {code} for {what}" + (f": {detail}" if detail else ""))


def network_problem(exc: BaseException) -> Exception:
    """Turn a low-level network error into Retry, or StopAll when retrying can't help."""
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    text = str(reason) or type(reason).__name__
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return StopAll(certificate_help(text), EXIT_NETWORK)
    if "407" in text and "proxy" in text.lower():
        return StopAll("The proxy needs a login. Run START-HERE.cmd -Proxy http://user:password@proxy:port", EXIT_NETWORK)
    if isinstance(reason, socket.gaierror):
        return Retry(f"can't look up the server address ({text})")
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in text.lower():
        return Retry("the connection went quiet")
    return Retry(f"network problem ({text})")


def disk_problem(exc: OSError, path: Path) -> Exception:
    """Turn a file error into StopAll (drive full or gone) or Retry (file locked for a moment)."""
    winerror = getattr(exc, "winerror", None)
    if exc.errno == errno.ENOSPC or winerror in (39, 112):
        return StopAll(
            f"The drive is full ({path.anchor or path}). Free up space, or set \"enabled\": false for a model in "
            "models.json, then run again.",
            EXIT_NO_SPACE,
        )
    drive_gone = bool(path.anchor) and not os.path.exists(path.anchor)
    if drive_gone or winerror in (21, 433, 483, 1117, 1167) or exc.errno in (errno.EIO, errno.ENODEV, errno.ENXIO):
        return StopAll(
            f"The drive stopped responding ({exc}). Check the cable or USB port, then run again; "
            "downloads continue where they stopped.",
            EXIT_DRIVE,
        )
    if isinstance(exc, PermissionError) or winerror in (5, 32, 33):
        return Retry(f"Windows kept the file locked for a moment, often antivirus scanning it ({exc})", wait=15.0)
    return StopAll(f"Can't write {path}: {exc}", EXIT_DRIVE)


def wait_hint(headers) -> float | None:
    """Seconds to wait from a Retry-After or RateLimit header, if the server sent one."""
    if headers is None:
        return None
    value = (headers.get("Retry-After") or "").strip()
    if value.isdigit():
        return min(3600.0, float(value))
    match = re.search(r"\bt=(\d+)", headers.get("RateLimit") or "")
    if match:
        return min(3600.0, float(match.group(1)) + 1)
    return None


def backoff(failures: int) -> float:
    """10 s, 20 s, 40 s, ... up to 5 minutes."""
    return float(min(300, 10 * 2 ** min(failures - 1, 5)))


# ----------------------------------------------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------------------------------------------

def fmt_size(n: float) -> str:
    if n >= GB:
        return f"{n / GB:,.1f} GB"
    if n >= MB:
        return f"{n / MB:,.1f} MB"
    if n >= 1000:
        return f"{n / 1000:,.0f} KB"
    return f"{n:,.0f} bytes"


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def long_path(path) -> str:
    """Windows refuses paths over 260 characters unless they start with \\\\?\\ ."""
    text = str(path)
    if WINDOWS and len(text) > 240 and not text.startswith("\\\\?\\"):
        text = os.path.abspath(text)
        text = "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text
    return text


def size_on_disk(path: Path) -> int:
    try:
        return os.stat(long_path(path)).st_size
    except OSError:
        return 0


def exists(path: Path) -> bool:
    return os.path.exists(long_path(path))


def remove(path: Path) -> None:
    try:
        os.remove(long_path(path))
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise disk_problem(exc, path)


def mask(url: str) -> str:
    return re.sub(r"//[^/@]+@", "//***@", url)


def valid_name(name: str) -> bool:
    """A file or folder name Windows can store."""
    if not name or name != name.strip() or name.endswith(".") or name in (".", ".."):
        return False
    if any(ch in name for ch in '<>:"/\\|?*') or any(ord(ch) < 32 for ch in name):
        return False
    return name.split(".")[0].upper() not in RESERVED_NAMES


def safe_repo_path(path: str) -> bool:
    """A file name from the repo that is safe to save inside the model folder on Windows."""
    return bool(path) and not path.startswith("/") and all(valid_name(part) for part in path.split("/"))


# ----------------------------------------------------------------------------------------------------------------
# Windows helpers
# ----------------------------------------------------------------------------------------------------------------

def keep_awake() -> None:
    """Stop Windows going to sleep while this runs (the screen can still turn off). Ends when the program ends."""
    if not WINDOWS:
        return
    try:
        import ctypes
        from ctypes import wintypes

        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        set_state.argtypes = (wintypes.DWORD,)
        set_state.restype = wintypes.DWORD
        es_continuous, es_system_required = 0x80000000, 0x00000001
        if not set_state(es_continuous | es_system_required):
            log.debug("SetThreadExecutionState failed")
    except Exception as exc:
        log.debug(f"keep_awake failed: {exc!r}")


def disable_quick_edit() -> None:
    """In the classic console window, clicking inside it pauses the program until a key is pressed.
    Turn that selection mode off while this runs, so a stray click can't freeze the downloads."""
    if not WINDOWS:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        handle = kernel32.GetStdHandle(-10)  # standard input
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        original = mode.value
        quick_edit, extended_flags = 0x0040, 0x0080
        kernel32.SetConsoleMode(handle, (original | extended_flags) & ~quick_edit)
        atexit.register(kernel32.SetConsoleMode, handle, original)
    except Exception as exc:
        log.debug(f"disable_quick_edit failed: {exc!r}")


def lock_folder(dest: Path):
    """Return an open lock file, or None if another copy of this program is already using the folder."""
    path = dest / ".downloader.lock"
    try:
        handle = open(long_path(path), "a+b")
    except OSError as exc:
        log.debug(f"no lock file ({exc!r})")
        return True
    try:
        if WINDOWS:
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError as exc:
        busy = (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK, getattr(errno, "EDEADLOCK", -1))
        if exc.errno in busy:
            handle.close()
            return None
        log.debug(f"folder lock not supported here ({exc!r})")
        return handle


# ----------------------------------------------------------------------------------------------------------------
# Console output: log lines plus one self-updating status line
# ----------------------------------------------------------------------------------------------------------------

class Console:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        try:
            self.interactive = sys.stdout.isatty()
        except (AttributeError, ValueError):
            self.interactive = False
        self.shown = 0

    def _clear(self) -> None:
        if self.shown:
            sys.stdout.write("\r" + " " * self.shown + "\r")
            self.shown = 0

    def line(self, text: str) -> None:
        with self.lock:
            self._clear()
            sys.stdout.write(text + "\n")
            sys.stdout.flush()

    def status(self, text: str) -> None:
        if not self.interactive:
            return
        with self.lock:
            text = text[: max(20, shutil.get_terminal_size((100, 25)).columns - 1)]
            self._clear()
            sys.stdout.write(text)
            sys.stdout.flush()
            self.shown = len(text)

    def finish(self) -> None:
        with self.lock:
            self._clear()
            sys.stdout.flush()


class ConsoleHandler(logging.Handler):
    def __init__(self, console: Console) -> None:
        super().__init__(logging.INFO)
        self.console = console

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record)
            if record.levelno >= logging.ERROR:
                text = "ERROR: " + text.lstrip()
            elif record.levelno >= logging.WARNING:
                text = "  ! " + text.lstrip()
            self.console.line(text)
        except Exception:
            self.handleError(record)


def setup_logging(dest: Path, console: Console) -> Path:
    logging.raiseExceptions = False  # if the drive disappears, don't print a traceback for every log line
    log_dir = dest / "_logs"
    os.makedirs(long_path(log_dir), exist_ok=True)
    log_file = log_dir / f"download-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.log"
    log.setLevel(logging.DEBUG)
    log.propagate = False
    file_handler = logging.FileHandler(long_path(log_file), encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s"))
    console_handler = ConsoleHandler(console)
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(file_handler)
    log.addHandler(console_handler)
    return log_file


# ----------------------------------------------------------------------------------------------------------------
# Hugging Face over plain HTTPS
# ----------------------------------------------------------------------------------------------------------------

def connect_ipv4_first(address, timeout=None, source_address=None, *args, **kwargs):
    """Like socket.create_connection, but tries IPv4 addresses first and gives up on each one sooner, so a
    network with broken IPv6 doesn't add a minute to every connection."""
    host, port = address[0], address[1]
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda info: info[0] != socket.AF_INET)
    read_timeout = timeout if isinstance(timeout, (int, float)) else None
    connect_timeout = min(read_timeout, CONNECT_TIMEOUT) if read_timeout else CONNECT_TIMEOUT
    last_error: OSError = OSError(f"no address found for {host}")
    for family, kind, proto, _, addr in infos:
        sock = None
        try:
            sock = socket.socket(family, kind, proto)
            sock.settimeout(connect_timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            sock.settimeout(read_timeout)
            return sock
        except OSError as exc:
            last_error = exc
            if sock is not None:
                sock.close()
    raise last_error


class _Connection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = connect_ipv4_first


class _HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Connection, req, context=self._context)


class Http:
    """urllib with the Windows certificate store, the system proxy, and the token sent only to huggingface.co."""

    def __init__(self, endpoint: str, token: str | None, timeout: float) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.hub_host = (urllib.parse.urlsplit(self.endpoint).hostname or "").lower()
        official = self.hub_host == "huggingface.co" or self.hub_host.endswith(".huggingface.co")
        self.token = token if official else None
        self.token_skipped = bool(token) and not official
        self.timeout = timeout
        self.lock = threading.Lock()
        context = ssl.create_default_context()  # on Windows this loads the Windows certificate store
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(),  # HTTPS_PROXY, or the proxy set in Windows
            _HttpsHandler(context=context),
            _Redirects(self),
        )

    def add_token(self, request: urllib.request.Request, url: str) -> None:
        # "Unredirected" so the token is never forwarded to the download servers a redirect points at.
        token = self.token
        if token and (urllib.parse.urlsplit(url).hostname or "").lower() == self.hub_host:
            request.add_unredirected_header("Authorization", "Bearer " + token)

    def drop_token(self) -> None:
        with self.lock:
            if self.token:
                self.token = None
                log.warning("Hugging Face rejected your token (expired or deleted?), so this continues without one. "
                            "You can make a new Read token at https://huggingface.co/settings/tokens")

    def open(self, url: str, headers: dict | None = None):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        self.add_token(request, url)
        return self.opener.open(request, timeout=self.timeout)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, http_client: Http) -> None:
        super().__init__()
        self.http_client = http_client

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Python before 3.11 doesn't follow 308 redirects; for a download they mean the same as 307.
        new = super().redirect_request(req, fp, 307 if code == 308 else code, msg, headers, newurl)
        if new is not None:
            self.http_client.add_token(new, newurl)
        return new

    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302


def find_token() -> str | None:
    """A Hugging Face token from HF_TOKEN or a saved `hf auth login`. Never printed."""
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    paths = []
    if os.environ.get("HF_TOKEN_PATH"):
        paths.append(Path(os.environ["HF_TOKEN_PATH"]))
    hf_home = os.environ.get("HF_HOME")
    paths.append(Path(hf_home) / "token" if hf_home else Path.home() / ".cache" / "huggingface" / "token")
    for path in paths:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            continue
        if value:
            return value
    return None


# ----------------------------------------------------------------------------------------------------------------
# The plan: which files from which repos
# ----------------------------------------------------------------------------------------------------------------

@dataclass(eq=False)
class Model:
    name: str
    repo: str
    revision: str
    folder: str
    include: list
    extras: list
    notes: str
    run: str
    dir: Path
    commit: str = ""
    files: list = field(default_factory=list)
    problem: str = ""


@dataclass(eq=False)
class RemoteFile:
    model: Model
    path: str
    size: int
    sha256: str | None
    blob_id: str | None
    endpoint: str

    @property
    def label(self) -> str:
        return f"{self.model.folder}/{self.path}"

    @property
    def identity(self) -> str:
        return self.sha256 or self.blob_id or f"size:{self.size}"

    @property
    def target(self) -> Path:
        return self.model.dir.joinpath(*self.path.split("/"))

    @property
    def part(self) -> Path:
        target = self.target
        return target.with_name(target.name + ".part")

    @property
    def checkpoint(self) -> Path:
        target = self.target
        return target.with_name(target.name + ".part.checkpoint")

    @property
    def url(self) -> str:
        return f"{self.endpoint}/{self.model.repo}/resolve/{self.model.commit}/{urllib.parse.quote(self.path, safe='/')}"

    def complete_on_disk(self) -> bool:
        return exists(self.target) and size_on_disk(self.target) == self.size

    def bytes_on_disk(self) -> int:
        if self.complete_on_disk():
            return self.size
        return min(size_on_disk(self.part), self.size)


def load_models(path: Path, dest: Path) -> list:
    try:
        raw = path.read_text(encoding="utf-8-sig")  # -sig: Notepad may add an invisible BOM
    except (OSError, ValueError) as exc:
        raise SetupError(f"Can't read {path}: {exc}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SetupError(
            f"{path.name} has a typo on line {exc.lineno}, column {exc.colno} ({exc.msg}). "
            "Look for a missing comma or quote, or a comma right before ] or }."
        )
    items = data.get("models") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise SetupError(f'{path.name} needs a "models" list.')
    models, folders = [], {}
    for number, item in enumerate(items, 1):
        where = f"{path.name}, model #{number}"
        if not isinstance(item, dict):
            raise SetupError(f"{where} must be written as {{ ... }}.")
        enabled = item.get("enabled", False)
        if not isinstance(enabled, bool):
            raise SetupError(f'{where}: "enabled" must be true or false, without quotes.')
        if not enabled:
            continue
        repo = item.get("repo")
        if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[\w.-]+", repo.strip()):
            raise SetupError(f'{where}: "repo" must look like "owner/name".')
        repo = repo.strip()
        revision = item.get("revision") or "main"
        if not isinstance(revision, str) or not re.fullmatch(r"[\w.\-/]+", revision):
            raise SetupError(f'{where}: "revision" must be a branch name, tag or commit id.')
        include = item.get("include")
        if not isinstance(include, list) or not include or not all(isinstance(p, str) and p.strip() for p in include):
            raise SetupError(f'{where}: "include" must be a list of file names or patterns.')
        extras = item.get("extras", [])
        if not isinstance(extras, list) or not all(isinstance(p, str) for p in extras):
            raise SetupError(f'{where}: "extras" must be a list (it can be empty).')
        folder = item.get("folder") or repo.split("/")[1]
        if not isinstance(folder, str) or not valid_name(folder):
            raise SetupError(f'{where}: "folder" can\'t contain \\ / : * ? " < > | or be a reserved Windows name.')
        if folders.setdefault(folder.lower(), repo) != repo:
            raise SetupError(f'{where}: the folder "{folder}" is already used by another repo; pick a different one.')
        models.append(Model(
            name=str(item.get("name") or repo), repo=repo, revision=revision, folder=folder,
            include=[p.strip() for p in include], extras=[p.strip() for p in extras if p.strip()],
            notes=str(item.get("notes") or ""), run=str(item.get("run") or ""), dir=dest / folder,
        ))
    if not models:
        raise SetupError(f'No model is turned on. Set "enabled": true for at least one model in {path.name}.')
    return models


def fetch_repo(http_client: Http, model: Model) -> dict:
    url = f"{http_client.endpoint}/api/models/{model.repo}"
    if model.revision != "main":
        url += "/revision/" + urllib.parse.quote(model.revision, safe="")
    url += "?blobs=true"
    problem: Exception = Retry("no answer yet")
    attempt = 0
    while attempt < 6:
        attempt += 1
        try:
            with http_client.open(url, {"Accept": "application/json"}) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            problem = http_problem(exc, f"the repo {model.repo}", model.repo, bool(http_client.token))
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            problem = network_problem(exc)
        except ValueError as exc:
            problem = Retry(f"Hugging Face sent an answer that couldn't be read ({exc})")
        if isinstance(problem, BadToken):
            http_client.drop_token()
            attempt -= 1
            continue
        if not isinstance(problem, Retry):
            raise problem
        if attempt < 6:
            wait = problem.wait if problem.wait is not None else min(60.0, 5.0 * 2 ** (attempt - 1))
            log.warning(f"Couldn't reach Hugging Face ({problem}); trying again in {fmt_duration(wait)}.")
            time.sleep(wait)
    raise StopAll(network_help(http_client.endpoint, str(problem)), EXIT_NETWORK)


def plan_models(models: list, http_client: Http) -> None:
    seen = set()
    for model in models:
        log.info(f"Checking {model.repo} ...")
        try:
            info = fetch_repo(http_client, model)
        except FileFailed as exc:
            model.problem = str(exc)
            log.error(f"{model.name}: {exc}")
            continue
        model.commit = str(info.get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", model.commit):
            model.problem = "Hugging Face didn't return a version id for this repo."
        elif info.get("disabled"):
            model.problem = "This repo has been disabled by Hugging Face."
        if model.problem:
            log.error(f"{model.name}: {model.problem}")
            continue
        siblings = {s["rfilename"]: s for s in info.get("siblings") or []
                    if isinstance(s, dict) and isinstance(s.get("rfilename"), str)}
        chosen, missing = {}, []
        for pattern in model.include:
            hits = [name for name in siblings if fnmatch.fnmatchcase(name, pattern)]
            if not hits:
                missing.append(pattern)
            chosen.update((name, siblings[name]) for name in hits)
        for pattern in model.extras:
            hits = [name for name in siblings if fnmatch.fnmatchcase(name, pattern)]
            if not hits:
                log.warning(f"{model.name}: the optional file {pattern} isn't in the repo any more; skipping it.")
            chosen.update((name, siblings[name]) for name in hits)
        if missing:
            examples = sorted(n for n in siblings if n.endswith((".gguf", ".safetensors")))[:6]
            model.problem = ("these names in models.json match no file in the repo, which may have changed: "
                             + ", ".join(missing) + (". Files there include: " + ", ".join(examples) if examples else ""))
        for name in sorted(chosen):
            if model.problem:
                break
            entry = chosen[name]
            lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else None
            size = entry.get("size")
            if size is None and lfs:
                size = lfs.get("size")
            sha = (lfs or {}).get("sha256")
            blob = entry.get("blobId")
            if not safe_repo_path(name):
                model.problem = f"the repo has a file name Windows can't store: {name}"
            elif not isinstance(size, int) or size < 0:
                model.problem = f"Hugging Face didn't report the size of {name}."
            elif (model.folder.lower(), name.lower()) not in seen:
                seen.add((model.folder.lower(), name.lower()))
                model.files.append(RemoteFile(
                    model=model, path=name, size=size,
                    sha256=sha if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha) else None,
                    blob_id=blob if (lfs is None and isinstance(blob, str) and re.fullmatch(r"[0-9a-f]{40}", blob)) else None,
                    endpoint=http_client.endpoint,
                ))
        if model.problem:
            model.files = []
            log.error(f"{model.name}: {model.problem}")


# ----------------------------------------------------------------------------------------------------------------
# Remembering which files were already checked
# ----------------------------------------------------------------------------------------------------------------

class Manifest:
    def __init__(self, folder: Path) -> None:
        self.path = folder / MANIFEST
        self.lock = threading.Lock()
        try:
            data = json.loads(Path(long_path(self.path)).read_text(encoding="utf-8"))
            files = data.get("files") if isinstance(data, dict) else None
            self.files = files if isinstance(files, dict) else {}
        except (OSError, ValueError):
            self.files = {}

    def is_checked(self, f: RemoteFile) -> bool:
        record = self.files.get(f.path)
        if not isinstance(record, dict):
            return False
        try:
            stat = os.stat(long_path(f.target))
            return (record.get("repo") == f.model.repo and record.get("size") == stat.st_size == f.size
                    and record.get("id") == f.identity and record.get("mtime_ns") == stat.st_mtime_ns)
        except (OSError, TypeError, ValueError):
            return False

    def record(self, f: RemoteFile) -> None:
        try:
            stat = os.stat(long_path(f.target))
            with self.lock:
                self.files[f.path] = {
                    "repo": f.model.repo, "commit": f.model.commit, "size": stat.st_size, "id": f.identity,
                    "mtime_ns": stat.st_mtime_ns, "checked": datetime.now().isoformat(timespec="seconds"),
                }
                temp = self.path.with_name(self.path.name + ".tmp")
                Path(long_path(temp)).write_text(
                    json.dumps({"kit_version": KIT_VERSION, "files": self.files}, indent=2), encoding="utf-8")
                os.replace(long_path(temp), long_path(self.path))
        except OSError as exc:  # only saves time: the file just gets checked again next run
            log.debug(f"couldn't update {self.path}: {exc!r}")


# ----------------------------------------------------------------------------------------------------------------
# Progress
# ----------------------------------------------------------------------------------------------------------------

class Progress:
    def __init__(self, total: int, on_disk: int) -> None:
        self.total = total
        self.on_disk = on_disk
        self.fetched = 0
        self.active = 0
        self.lock = threading.Lock()
        self.samples = collections.deque()

    def add(self, n: int) -> None:
        with self.lock:
            self.on_disk += n
            self.fetched += n

    def drop(self, n: int) -> None:
        with self.lock:
            self.on_disk = max(0, self.on_disk - max(0, n))

    def text(self) -> str:
        now = time.monotonic()
        with self.lock:
            self.samples.append((now, self.fetched))
            while len(self.samples) > 2 and now - self.samples[0][0] > 30:
                self.samples.popleft()
            start_time, start_bytes = self.samples[0]
            speed = (self.fetched - start_bytes) / (now - start_time) if now - start_time >= 1 else 0.0
            done, total, active = self.on_disk, self.total, self.active
        percent = 100.0 * done / total if total else 100.0
        text = f"  {percent:5.1f}%  {fmt_size(done)} of {fmt_size(total)} | {fmt_size(speed)}/s | {active} at work"
        if speed > 0 and total > done:
            text += f" | about {fmt_duration((total - done) / speed)} left"
        return text


def report_progress(progress: Progress, console: Console, stop: threading.Event) -> None:
    last_line = time.monotonic()
    while not stop.wait(1.0):
        text = progress.text()
        console.status(text)
        if time.monotonic() - last_line >= (300 if console.interactive else 60):
            (log.debug if console.interactive else log.info)(text.strip())
            last_line = time.monotonic()


# ----------------------------------------------------------------------------------------------------------------
# Downloading one file
# ----------------------------------------------------------------------------------------------------------------

class Checksum:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.hasher = hashlib.sha256()
        self.count = 0

    def update(self, data: bytes) -> None:
        self.hasher.update(data)
        self.count += len(data)


def read_into(checksum: Checksum, path: Path, length: int, stop: threading.Event) -> None:
    checksum.reset()
    try:
        with open(long_path(path), "rb") as handle:
            while checksum.count < length:
                if stop.is_set():
                    raise Stopped()
                chunk = handle.read(min(8 * CHUNK, length - checksum.count))
                if not chunk:
                    break
                checksum.update(chunk)
    except OSError as exc:
        raise disk_problem(exc, path)


def git_blob_sha1(path: Path, size: int) -> str:
    hasher = hashlib.sha1(b"blob %d\0" % size)
    try:
        with open(long_path(path), "rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                hasher.update(chunk)
    except OSError as exc:
        raise disk_problem(exc, path)
    return hasher.hexdigest()


def matches(f: RemoteFile, path: Path, stop: threading.Event) -> bool:
    """Does the file at `path` match the checksum Hugging Face published?"""
    if f.sha256:
        checksum = Checksum()
        read_into(checksum, path, f.size, stop)
        return checksum.count == f.size and checksum.hasher.hexdigest() == f.sha256
    if f.blob_id:
        return git_blob_sha1(path, f.size) == f.blob_id
    return True


def parse_content_range(value: str | None):
    match = re.fullmatch(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*", value or "")
    if not match:
        return None, None
    return int(match.group(1)), (None if match.group(3) == "*" else int(match.group(3)))


def read_checkpoint(path: Path) -> dict | None:
    try:
        data = json.loads(Path(long_path(path)).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("bytes"), int) else None
    except (OSError, ValueError):
        return None


class Downloader:
    def __init__(self, http_client: Http, args, progress: Progress, manifests: dict) -> None:
        self.http = http_client
        self.args = args
        self.progress = progress
        self.manifests = manifests
        self.stop = threading.Event()

    # -- the whole run -----------------------------------------------------------------------------------------

    def run(self, files: list, console: Console) -> dict:
        work = queue.Queue()
        for f in files:
            work.put(f)
        failures: dict = {}
        stop_all: list = []

        def worker() -> None:
            while not self.stop.is_set():
                try:
                    f = work.get_nowait()
                except queue.Empty:
                    return
                with self.progress.lock:
                    self.progress.active += 1
                try:
                    self.download(f)
                except FileFailed as exc:
                    failures[f] = str(exc)
                    log.error(f"{f.label}: {exc}")
                except StopAll as exc:
                    stop_all.append(exc)
                    self.stop.set()
                except Stopped:
                    pass
                except Exception as exc:  # a bug or something unexpected: keep the other downloads going
                    failures[f] = f"unexpected problem: {exc!r}"
                    log.exception(f"{f.label}: unexpected problem")
                finally:
                    with self.progress.lock:
                        self.progress.active -= 1

        threads = [threading.Thread(target=worker, name=f"download-{n + 1}", daemon=True)
                   for n in range(max(1, min(self.args.parallel, len(files))))]
        stop_status = threading.Event()
        status = threading.Thread(target=report_progress, args=(self.progress, console, stop_status),
                                  name="progress", daemon=True)
        status.start()
        for thread in threads:
            thread.start()
        try:
            while any(thread.is_alive() for thread in threads):
                for thread in threads:
                    thread.join(timeout=0.5)  # short waits so Ctrl+C is noticed quickly on Windows
        except KeyboardInterrupt:
            self.stop.set()
            log.info("Stopping: saving progress so every file can continue later...")
            deadline = time.monotonic() + 20
            for thread in threads:
                thread.join(timeout=max(0.1, deadline - time.monotonic()))
            raise Stopped()
        finally:
            stop_status.set()
            status.join(timeout=2)
            console.finish()
        if stop_all:
            raise stop_all[0]
        return failures

    # -- one file ----------------------------------------------------------------------------------------------

    def already_done(self, f: RemoteFile) -> bool:
        if not exists(f.target):
            return False
        if size_on_disk(f.target) != f.size:
            log.warning(f"{f.label} on the drive has the wrong size; downloading it again.")
            remove(f.target)
            return False
        manifest = self.manifests[f.model.dir]
        good = True
        if not (self.args.no_verify or (manifest.is_checked(f) and not self.args.recheck)):
            if f.size > 2 * GB:
                log.info(f"  Checking {f.label}, which is already on the drive ({fmt_size(f.size)})...")
            good = matches(f, f.target, self.stop)
        if not good:
            log.warning(f"{f.label} on the drive doesn't match the published checksum; downloading it again.")
            remove(f.target)
            self.progress.drop(f.size)
            return False
        manifest.record(f)
        if exists(f.part):  # left over from an earlier attempt
            remove(f.part)
        remove(f.checkpoint)
        return True

    def trim_to_checkpoint(self, f: RemoteFile) -> None:
        """After a power cut or a pulled cable, the end of a .part file can hold zeros instead of data. Cut it back
        to the last point known to be safely on the drive. Start over if the file changed on Hugging Face since."""
        have = size_on_disk(f.part)
        if not have:
            remove(f.checkpoint)
            return
        saved = read_checkpoint(f.checkpoint)
        if saved is not None and saved.get("id") not in (None, f.identity):
            log.info(f"  {f.label} changed on Hugging Face since the last run, so it starts again.")
            keep = 0
        elif saved is not None and saved["bytes"] >= have:
            return
        else:
            keep = saved["bytes"] if saved is not None else 0
        try:
            with open(long_path(f.part), "r+b") as handle:
                handle.truncate(keep)
        except OSError as exc:
            raise disk_problem(exc, f.part)
        log.debug(f"{f.label}: trimmed the unfinished file from {have} to {keep} bytes")
        self.progress.drop(min(have, f.size) - min(keep, f.size))

    def download(self, f: RemoteFile) -> None:
        if self.already_done(f):
            return
        try:
            os.makedirs(long_path(f.target.parent), exist_ok=True)
        except OSError as exc:
            raise disk_problem(exc, f.target.parent)
        self.trim_to_checkpoint(f)
        verify = not self.args.no_verify
        checksum = Checksum() if (verify and f.sha256) else None
        failures = 0
        bad_checksums = 0
        have = size_on_disk(f.part)
        log.info(f"  Downloading {f.label} ({fmt_size(f.size)})"
                 + (f", continuing from {fmt_size(have)}" if have else ""))
        while True:
            if self.stop.is_set():
                raise Stopped()
            have = size_on_disk(f.part)
            if have > f.size:
                remove(f.part)
                remove(f.checkpoint)
                self.progress.drop(f.size)
                have = 0
            if checksum is not None and checksum.count != have:
                if have > 2 * GB:
                    log.info(f"  {f.label}: re-reading the {fmt_size(have)} already downloaded to continue its checksum...")
                read_into(checksum, f.part, have, self.stop)
                if checksum.count != have:
                    continue
            if have < f.size or not exists(f.part):  # (an empty file still needs creating)
                try:
                    self.transfer(f, have, checksum)
                except Retry as exc:
                    if self.stop.is_set():
                        raise Stopped()
                    if size_on_disk(f.part) > have:  # it got further before the problem: carry straight on
                        failures = 0
                        log.debug(f"{f.label}: {exc}; continuing")
                        if self.stop.wait(2):
                            raise Stopped()
                        continue
                    failures += 1
                    if failures > self.args.retries:
                        raise FileFailed(f"gave up after {self.args.retries} tries in a row without progress ({exc})")
                    wait = exc.wait if exc.wait is not None else backoff(failures)
                    log.warning(f"{f.label}: {exc}. Trying again in {fmt_duration(wait)} "
                                f"(try {failures} of {self.args.retries}).")
                    if self.stop.wait(wait):
                        raise Stopped()
                    continue
                if self.stop.is_set():
                    raise Stopped()
                continue  # loop round to check the size again
            # The whole file is on disk as .part: check it, then put it in place.
            if verify and not self.part_is_good(f, checksum):
                bad_checksums += 1
                remove(f.part)
                remove(f.checkpoint)
                self.progress.drop(f.size)
                if checksum is not None:
                    checksum.reset()
                if bad_checksums >= 2:
                    raise FileFailed("downloaded twice and the checksum was wrong both times; "
                                     "the file on Hugging Face may be broken")
                log.warning(f"{f.label}: the checksum didn't match, so it's downloading again from the start.")
                continue
            self.move_into_place(f)
            remove(f.checkpoint)
            self.manifests[f.model.dir].record(f)
            log.info(f"  Finished {f.label}")
            return

    def part_is_good(self, f: RemoteFile, checksum: Checksum | None) -> bool:
        if checksum is not None:
            return checksum.count == f.size and checksum.hasher.hexdigest() == f.sha256
        return matches(f, f.part, self.stop)

    def save_point(self, out, f: RemoteFile, have: int) -> None:
        """Make sure the first `have` bytes are really on the drive, then write that number down, so a power cut
        costs at most the last few MB of each file instead of the whole file."""
        try:
            out.flush()
            os.fsync(out.fileno())
            temp = f.checkpoint.with_name(f.checkpoint.name + ".tmp")
            with open(long_path(temp), "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"bytes": have, "id": f.identity}))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(long_path(temp), long_path(f.checkpoint))
        except OSError as exc:
            raise disk_problem(exc, f.part)

    def transfer(self, f: RemoteFile, have: int, checksum: Checksum | None) -> None:
        """Append the rest of the file to f.part. Raises Retry, FileFailed or StopAll."""
        if f.size == 0:
            try:
                open(long_path(f.part), "wb").close()
            except OSError as exc:
                raise disk_problem(exc, f.part)
            return
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            response = self.http.open(f.url, headers)
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                exc.close()
                raise FileFailed("the file on Hugging Face is smaller than its listing said; run again to refresh the plan")
            problem = http_problem(exc, f.label, f.model.repo, bool(self.http.token))
            if isinstance(problem, BadToken):
                self.http.drop_token()
                raise Retry("Hugging Face rejected the token, so this continues without one", wait=1.0)
            raise problem
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            raise network_problem(exc)
        with response:
            status = response.getcode()
            if status == 206:
                start, total = parse_content_range(response.headers.get("Content-Range"))
                if total is not None and total != f.size:
                    raise FileFailed(f"the file on Hugging Face is {fmt_size(total)}, not the {fmt_size(f.size)} "
                                     "its listing said; run again to refresh the plan")
                if start != have:
                    raise Retry(f"the server resumed at the wrong place ({start} instead of {have})")
                mode = "ab"
            elif status == 200:
                length = response.headers.get("Content-Length")
                if length and length.isdigit() and int(length) != f.size:
                    raise FileFailed(f"the file on Hugging Face is {fmt_size(int(length))}, not the {fmt_size(f.size)} "
                                     "its listing said; run again to refresh the plan")
                if have:
                    log.info(f"  {f.label}: the server can't continue this file, so it starts over.")
                    self.progress.drop(have)
                    have = 0
                remove(f.checkpoint)
                mode = "wb"
                if checksum is not None:
                    checksum.reset()
            else:
                raise Retry(f"unexpected answer from the server (HTTP {status})")
            try:
                out = open(long_path(f.part), mode)
            except OSError as exc:
                raise disk_problem(exc, f.part)
            saved = have
            try:
                while not self.stop.is_set():
                    try:
                        chunk = response.read(CHUNK)
                    except (http.client.HTTPException, OSError) as exc:
                        raise network_problem(exc)
                    if not chunk:
                        break
                    if have + len(chunk) > f.size:
                        raise FileFailed("the server sent more data than the file should have")
                    try:
                        out.write(chunk)
                    except OSError as exc:
                        raise disk_problem(exc, f.part)
                    if checksum is not None:
                        checksum.update(chunk)
                    have += len(chunk)
                    self.progress.add(len(chunk))
                    if have - saved >= SYNC_EVERY:
                        self.save_point(out, f, have)
                        saved = have
            finally:
                try:
                    if have != saved:
                        self.save_point(out, f, have)
                except Exception:
                    pass
                try:
                    out.close()
                except OSError:
                    pass
        if have < f.size and not self.stop.is_set():
            raise Retry("the connection closed before the file was complete")

    def move_into_place(self, f: RemoteFile) -> None:
        for attempt in range(1, 61):
            try:
                os.replace(long_path(f.part), long_path(f.target))
                return
            except PermissionError as exc:  # antivirus or the search indexer holding the file for a moment
                if attempt == 60:
                    raise FileFailed(f"Windows kept {f.part.name} locked for 5 minutes, so it couldn't be renamed ({exc})")
                if self.stop.wait(5):
                    raise Stopped()
            except OSError as exc:
                raise disk_problem(exc, f.target)


# ----------------------------------------------------------------------------------------------------------------
# Plan display, summary, README
# ----------------------------------------------------------------------------------------------------------------

def main_gguf(model: Model) -> str | None:
    ggufs = [f.path for f in model.files if f.path.lower().endswith(".gguf")
             and not re.search(r"(^|/)(mmproj|dflash)|imatrix|lora", f.path, re.IGNORECASE)]
    first = [p for p in ggufs if re.search(r"-00001-of-\d{5}\.gguf$", p)]
    return (first or ggufs or [None])[0]


def show_plan(models: list, dest: Path, total: int, need: int, free: int) -> None:
    log.info("")
    log.info(f"Plan: save into {dest}")
    for number, model in enumerate(models, 1):
        log.info(f"  {number}. {model.name}")
        log.info(f"     https://huggingface.co/{model.repo}"
                 + (f" (version {model.revision})" if model.revision != "main" else ""))
        if model.problem:
            log.info(f"     SKIPPED: {model.problem}")
            continue
        size = sum(f.size for f in model.files)
        here = sum(f.bytes_on_disk() for f in model.files)
        log.info(f"     {len(model.files)} files, {fmt_size(size)}"
                 + (f" (already on the drive: {fmt_size(here)})" if here else ""))
    log.info(f"  Total {fmt_size(total)}, of which {fmt_size(need)} still has to be downloaded.")
    log.info(f"  Free space on the drive: {fmt_size(free)}.")
    if need:
        log.info(f"  Rough time: {fmt_duration(need / (50 * MB))} at 50 MB/s (a fast line), "
                 f"{fmt_duration(need / (12.5 * MB))} at 12.5 MB/s (100 Mbit/s).")


def write_readme(dest: Path, models: list) -> None:
    lines = [f"Models downloaded with the model download kit. Updated {datetime.now():%Y-%m-%d %H:%M}.", ""]
    for model in models:
        lines.append(model.name)
        lines.append(f"  Folder:  {model.dir}")
        lines.append(f"  Source:  https://huggingface.co/{model.repo}"
                     + (f"  (version {model.commit[:12]})" if model.commit else ""))
        if model.problem:
            lines.append(f"  Problem: {model.problem}")
        elif model.files:
            complete = sum(1 for f in model.files if f.complete_on_disk())
            state = "complete" if complete == len(model.files) else "not finished, run START-HERE.cmd again"
            lines.append(f"  Status:  {state} ({complete} of {len(model.files)} files, "
                         f"{fmt_size(sum(f.size for f in model.files))})")
        main_file = main_gguf(model)
        if model.run:
            lines.append(f"  Start:   from that folder, run  {model.run}")
        elif main_file:
            lines.append(f"  Start:   from that folder, run  llama-server -m {main_file} --jinja")
        if model.notes:
            lines.append(f"  Notes:   {model.notes}")
        lines.append("")
    try:
        Path(long_path(dest / "README-MODELS.txt")).write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        log.debug(f"couldn't write README-MODELS.txt: {exc!r}")


def confirm() -> bool:
    try:
        answer = input("Start downloading? Type y and press Enter (anything else cancels): ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


# ----------------------------------------------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(description="Download the models in models.json from Hugging Face.")
    parser.add_argument("--dest", required=True, help=r"folder for the models, e.g. E:\AI-Models")
    parser.add_argument("--models", required=True, help="path to models.json")
    parser.add_argument("--parallel", type=int, default=4, help="files downloaded at the same time, 1-8 (default 4)")
    parser.add_argument("--retries", type=int, default=40,
                        help="tries in a row without progress before giving up on a file (default 40, about 3 hours)")
    parser.add_argument("--timeout", type=float, default=60, help="seconds to wait on a silent connection (default 60)")
    parser.add_argument("--no-verify", action="store_true", help="skip the SHA-256 checks")
    parser.add_argument("--recheck", action="store_true", help="check every finished file again, even ones checked before")
    parser.add_argument("--dry-run", action="store_true", help="show the plan, download nothing")
    parser.add_argument("--yes", action="store_true", help="start without asking")
    args = parser.parse_args(argv)
    args.parallel = max(1, min(8, args.parallel))
    args.retries = max(1, args.retries)
    args.timeout = max(10.0, args.timeout)
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if sys.version_info < (3, 8):
        print("This needs Python 3.8 or newer.", file=sys.stderr)
        return EXIT_SETUP
    dest = Path(os.path.abspath(os.path.expanduser(args.dest)))
    try:
        os.makedirs(long_path(dest), exist_ok=True)
    except OSError as exc:
        print(f"ERROR: can't create {dest}: {exc}", file=sys.stderr)
        return EXIT_SETUP
    console = Console()
    try:
        log_file = setup_logging(dest, console)
    except OSError as exc:
        print(f"ERROR: can't write to {dest}: {exc}", file=sys.stderr)
        return EXIT_SETUP

    endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
    token = find_token()
    log.info(f"Model download kit {KIT_VERSION}. Log file: {log_file}")
    log.debug(f"python {sys.version} on {sys.platform}; endpoint {endpoint}; token: {'yes' if token else 'no'}; "
              f"proxies: {[mask(v) for v in urllib.request.getproxies().values()]}; args: {vars(args)}")

    lock = lock_folder(dest)
    if lock is None:
        log.error("Another download window is already working on this folder. Close it first, or let it finish.")
        return EXIT_SETUP
    disable_quick_edit()
    keep_awake()

    try:
        models = load_models(Path(args.models), dest)
    except SetupError as exc:
        log.error(str(exc))
        return EXIT_SETUP
    http_client = Http(endpoint, token, args.timeout)
    if http_client.token_skipped:
        log.info(f"Hugging Face token: found, but not sent to {http_client.hub_host} (it's only sent to huggingface.co).")
    else:
        log.info(f"Hugging Face token: {'yes' if token else 'no (fine for public models)'}")

    try:
        plan_models(models, http_client)
    except StopAll as exc:
        log.error(str(exc))
        return exc.code
    except KeyboardInterrupt:
        log.info("Stopped before anything was downloaded.")
        return EXIT_STOPPED

    files = [f for model in models for f in model.files]
    total = sum(f.size for f in files)
    on_disk = sum(f.bytes_on_disk() for f in files)
    need = total - on_disk
    free = shutil.disk_usage(long_path(dest)).free
    show_plan(models, dest, total, need, free)
    problems = [model for model in models if model.problem]
    margin = 3 * GB + need // 100
    enough_space = need + margin <= free
    if not enough_space:
        log.error(f"Not enough free space: this needs {fmt_size(need)} plus {fmt_size(margin)} spare, but the drive "
                  f"has {fmt_size(free)} free. Set \"enabled\": false for a model in models.json, or free up space.")
    if args.dry_run:
        write_readme(dest, models)
        log.info("Dry run: nothing was downloaded.")
        return EXIT_SOME_FAILED if problems else (EXIT_OK if enough_space else EXIT_NO_SPACE)
    if not enough_space:
        return EXIT_NO_SPACE
    if not files:
        log.error("Nothing to download.")
        return EXIT_SOME_FAILED
    if not args.yes:
        try:
            if not confirm():
                log.info("Cancelled. Nothing was downloaded.")
                return EXIT_STOPPED
        except KeyboardInterrupt:
            log.info("Cancelled. Nothing was downloaded.")
            return EXIT_STOPPED

    # Smaller models first, so the quick ones are ready to use while the big one is still coming.
    order = sorted((m for m in models if m.files), key=lambda m: sum(f.size for f in m.files))
    queue_files = [f for model in order for f in model.files]
    manifests = {model.dir: Manifest(model.dir) for model in models}
    progress = Progress(total, on_disk)
    downloader = Downloader(http_client, args, progress, manifests)
    started = time.monotonic()
    log.info("")
    log.info(f"Downloading {min(args.parallel, len(queue_files))} files at a time. "
             "You can close this window whenever you like; run START-HERE.cmd again to continue.")
    try:
        failures = downloader.run(queue_files, console)
    except Stopped:
        write_readme(dest, models)
        log.info("Stopped. Finished files are kept, and unfinished ones continue from where they were "
                 "when you run START-HERE.cmd again.")
        return EXIT_STOPPED
    except StopAll as exc:
        write_readme(dest, models)
        log.error(str(exc))
        return exc.code
    write_readme(dest, models)

    log.info("")
    log.info(f"Downloaded {fmt_size(progress.fetched)} in {fmt_duration(time.monotonic() - started)}.")
    for model in models:
        if model.problem:
            log.info(f"  SKIPPED  {model.name}: {model.problem}")
            continue
        failed = [f for f in model.files if f in failures]
        log.info(f"  {'OK      ' if not failed else 'FAILED  '}{model.name} -> {model.dir}")
        for f in failed:
            log.info(f"           {f.path}: {failures[f]}")
    log.info(f"How to start each model is in {dest / 'README-MODELS.txt'}")
    if failures or problems:
        log.info("Run START-HERE.cmd again to retry what failed; finished files won't download again.")
        return EXIT_SOME_FAILED
    log.info("All done.")
    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped. Run it again to continue where it left off.")
        sys.exit(EXIT_STOPPED)
