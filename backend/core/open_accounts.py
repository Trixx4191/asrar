"""Open-model accounts: OpenRouter (browser sign-in) and Ollama (this computer).

OpenRouter: the official OAuth PKCE flow gives Asrār a key on the user's own
account, so no key is copied by hand. The key stays in a private file in the
account folder. OpenRouter's free models (":free") cost nothing, within its
daily limits.

Ollama: runs open models locally, including abliterated and uncensored
community builds. No account and no data leaves the computer.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from core import account_home

OPENROUTER = "https://openrouter.ai"
OLLAMA = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434").rstrip("/")
LOGIN_TIMEOUT = 600

# Words in a model's id or name that mark an uncensored or abliterated build.
UNCENSORED = re.compile(r"abliterat|uncensor|venice|dolphin|\bhermes|\blexi\b|nsfw|unfilter|unaligned|josiefied|huihui", re.I)

# Local models worth suggesting; the user downloads them with Ollama.
OLLAMA_SUGGESTIONS = [
    {"name": "huihui_ai/qwen3-abliterated:8b", "size": "5 GB", "uncensored": True,
     "about": "Qwen 3 8B with refusals removed (abliterated). Good general and coding model."},
    {"name": "huihui_ai/gemma3-abliterated:12b", "size": "8 GB", "uncensored": True,
     "about": "Gemma 3 12B, abliterated. Strong writing and reasoning."},
    {"name": "huihui_ai/deepseek-r1-abliterated:8b", "size": "5 GB", "uncensored": True,
     "about": "DeepSeek R1 distill with visible reasoning, abliterated."},
    {"name": "dolphin3:8b", "size": "5 GB", "uncensored": True,
     "about": "Dolphin 3 (Llama 3.1 8B), tuned to follow instructions without refusing."},
    {"name": "qwen2.5-coder:7b", "size": "5 GB", "uncensored": False,
     "about": "Qwen 2.5 Coder 7B. Fast local coding model."},
    {"name": "llama3.2:3b", "size": "2 GB", "uncensored": False,
     "about": "Small and quick; runs on most laptops."},
]


class OpenAccountError(RuntimeError):
    pass


# --------------------------------------------------------------- OpenRouter

def _key_path() -> Path:
    return account_home.default_home("openrouter") / "key.json"


def openrouter_key() -> str:
    try:
        value = json.loads(_key_path().read_text(encoding="utf-8")).get("key")
    except (OSError, ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def _save_key(key: str) -> None:
    home = account_home.prepare(account_home.default_home("openrouter"), "openrouter")
    path = home / "key.json"
    temporary = home / ".key.json.tmp"
    temporary.write_text(json.dumps({"key": key, "created_at": int(time.time())}), encoding="utf-8")
    if os.name != "nt":
        temporary.chmod(0o600)
    os.replace(temporary, path)


class OpenRouterAccount:
    def __init__(self):
        self.login: dict | None = None
        self.login_error: str | None = None
        self._task: asyncio.Task | None = None
        self._server: asyncio.base_events.Server | None = None
        self._lock = asyncio.Lock()
        self._models: tuple[float, list] | None = None

    async def status(self) -> dict:
        key = openrouter_key()
        info = None
        message = self.login_error
        if key:
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.get(f"{OPENROUTER}/api/v1/key", headers={"Authorization": f"Bearer {key}"})
                if response.status_code in (401, 403):
                    message = "OpenRouter no longer accepts this sign-in. Sign in again."
                    key = ""
                elif response.status_code == 200:
                    data = response.json().get("data") or {}
                    info = {"label": data.get("label"), "usage": data.get("usage"), "limit": data.get("limit"),
                            "free_tier": data.get("is_free_tier")}
            except (httpx.HTTPError, ValueError):
                info = None  # offline: keep showing the stored sign-in
        return {"installed": True, "connected": bool(key), "account": info,
                "login": dict(self.login) if self.login else None, "message": message}

    async def begin_login(self) -> dict:
        async with self._lock:
            if self.login and self._task and not self._task.done():
                return dict(self.login)
            self.login_error = None
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            state = secrets.token_urlsafe(16)
            result: asyncio.Future = asyncio.get_running_loop().create_future()

            async def handle(reader, writer):
                try:
                    line = await asyncio.wait_for(reader.readline(), 10)
                    parts = line.decode("ascii", "replace").split(" ")
                    target = urlsplit(parts[1] if len(parts) > 1 else "")
                    query = parse_qs(target.query)
                    if target.path != f"/callback/{state}":
                        status, body = "404 Not Found", "Not found"
                    elif not query.get("code"):
                        status, body = "400 Bad Request", "This sign-in link is not the one Asrār started."
                    else:
                        if not result.done():
                            result.set_result(query["code"][0])
                        status, body = "200 OK", "Signed in to OpenRouter. You can close this tab and return to Asrār."
                    data = body.encode()
                    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                                 f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
                    await writer.drain()
                except (OSError, asyncio.TimeoutError):
                    pass
                finally:
                    writer.close()

            self._server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = self._server.sockets[0].getsockname()[1]
            callback = f"http://localhost:{port}/callback/{state}"
            url = f"{OPENROUTER}/auth?" + urlencode({"callback_url": callback, "code_challenge": challenge,
                                                     "code_challenge_method": "S256"})
            self.login = {"loginId": secrets.token_hex(8), "authUrl": url}
            self._task = asyncio.create_task(self._finish(result, verifier))
            return dict(self.login)

    async def _finish(self, result: asyncio.Future, verifier: str) -> None:
        try:
            code = await asyncio.wait_for(result, LOGIN_TIMEOUT)
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(f"{OPENROUTER}/api/v1/auth/keys", json={
                    "code": code, "code_verifier": verifier, "code_challenge_method": "S256"})
            if response.status_code != 200:
                raise OpenAccountError(f"OpenRouter refused the sign-in (HTTP {response.status_code}). Try again.")
            key = (response.json() or {}).get("key")
            if not isinstance(key, str) or not key:
                raise OpenAccountError("OpenRouter did not return a key. Try again.")
            _save_key(key)
            self._models = None
        except asyncio.TimeoutError:
            self.login_error = "OpenRouter sign-in timed out. Try again."
        except asyncio.CancelledError:
            raise
        except (OpenAccountError, httpx.HTTPError, ValueError) as exc:
            self.login_error = str(exc) if isinstance(exc, OpenAccountError) else "Could not reach OpenRouter. Try again."
        finally:
            self.login = None
            if self._server:
                self._server.close()
                self._server = None

    async def cancel_login(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self.login = None

    async def logout(self) -> None:
        await self.cancel_login()
        _key_path().unlink(missing_ok=True)
        self.login_error = None

    async def models(self, free_only: bool = True) -> list[dict]:
        if not self._models or time.monotonic() - self._models[0] > 600:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(f"{OPENROUTER}/api/v1/models")
            response.raise_for_status()
            self._models = (time.monotonic(), response.json().get("data") or [])
        rows = []
        for item in self._models[1]:
            pricing = item.get("pricing") or {}
            free = str(pricing.get("prompt")) in {"0", "0.0"} and str(pricing.get("completion")) in {"0", "0.0"}
            if free_only and not free:
                continue
            text = f"{item.get('id', '')} {item.get('name', '')}"
            params = item.get("supported_parameters") or []
            rows.append({"id": item.get("id"), "name": item.get("name"), "free": free,
                         "context": item.get("context_length"), "tools": "tools" in params,
                         "uncensored": bool(UNCENSORED.search(text)),
                         "description": (item.get("description") or "")[:240]})
        rows.sort(key=lambda row: (not row["uncensored"], not row["tools"], row["name"] or ""))
        return rows


# ------------------------------------------------------------------ Ollama

class OllamaRuntime:
    def __init__(self):
        self.pulls: dict[str, dict] = {}

    async def status(self) -> dict:
        import shutil
        installed = bool(shutil.which("ollama"))
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                version = (await client.get(f"{OLLAMA}/api/version")).json().get("version")
                tags = (await client.get(f"{OLLAMA}/api/tags")).json().get("models") or []
        except (httpx.HTTPError, ValueError):
            return {"installed": installed, "running": False, "connected": False, "models": [],
                    "message": None if not installed else "Ollama is installed but not running. Start it with: ollama serve"}
        models = [{"name": tag.get("name"), "size": tag.get("size"),
                   "family": (tag.get("details") or {}).get("family"),
                   "parameters": (tag.get("details") or {}).get("parameter_size"),
                   "uncensored": bool(UNCENSORED.search(tag.get("name") or ""))} for tag in tags]
        return {"installed": True, "running": True, "connected": True, "version": version, "models": models,
                "pulls": {name: dict(state) for name, state in self.pulls.items()}}

    async def pull(self, name: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9._/-]+(:[A-Za-z0-9._-]+)?", name or ""):
            raise OpenAccountError("That is not an Ollama model name.")
        state = self.pulls.get(name)
        if state and state.get("status") not in {"done", "error"}:
            return dict(state)
        self.pulls[name] = {"status": "starting", "completed": 0, "total": 0}
        asyncio.create_task(self._pull(name))
        return dict(self.pulls[name])

    async def _pull(self, name: str) -> None:
        state = self.pulls[name]
        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("POST", f"{OLLAMA}/api/pull", json={"model": name, "stream": True}) as response:
                    async for line in response.aiter_lines():
                        if not line.strip():
                            continue
                        data = json.loads(line)
                        if data.get("error"):
                            raise OpenAccountError(str(data["error"])[:200])
                        state.update(status=data.get("status", "downloading"),
                                     completed=data.get("completed", state.get("completed", 0)),
                                     total=data.get("total", state.get("total", 0)))
            state["status"] = "done"
        except (OpenAccountError, httpx.HTTPError, ValueError) as exc:
            state.update(status="error", error=str(exc) if isinstance(exc, OpenAccountError) else "Ollama is not reachable.")

    async def remove(self, name: str) -> None:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.request("DELETE", f"{OLLAMA}/api/delete", json={"model": name})
        if response.status_code not in (200, 404):
            raise OpenAccountError(f"Ollama could not remove {name}.")
        self.pulls.pop(name, None)


openrouter = OpenRouterAccount()
ollama = OllamaRuntime()
