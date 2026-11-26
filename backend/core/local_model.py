"""On-demand lifecycle for Asrar's bundled local model server."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import httpx


ROOT = Path(__file__).resolve().parents[2]
MODEL_KEY = "local-lfm3-1.7b"
MODEL_FILE = ROOT / "models" / "lfm3-1.7b" / "LFM3-1.7B-Q4_K_M.gguf"
RUNTIME_DIR = ROOT / "bin" / "llama.cpp"
SERVER = RUNTIME_DIR / "llama-server"
LOG_FILE = ROOT / "logs" / "asrar-local-model.log"
PID_FILE = ROOT / "logs" / "asrar-local-model.pid"

_START_LOCK = asyncio.Lock()
_SERVER_PROCESS: subprocess.Popen | None = None


def _endpoint(model: dict) -> tuple[str, str, int]:
    from providers.configuration import connection_config

    config = connection_config(model["provider"], model)
    parsed = urlsplit(config["api_base"])
    if not config["local"] or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The configured local model endpoint must use a loopback host")
    host = parsed.hostname or "127.0.0.1"
    health_host = f"[{host}]" if ":" in host else host
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return config["api_base"], f"{parsed.scheme}://{health_host}:{port}/health", port


async def _healthy(url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(url)
        return response.is_success
    except httpx.HTTPError:
        return False


async def start_local_model(key: str, model: dict) -> dict:
    """Start LFM3 on demand, or reuse the existing healthy server."""
    global _SERVER_PROCESS

    if key != MODEL_KEY or model.get("provider") != "local-llama":
        raise ValueError(f"Model '{key}' is not Asrar's managed local model")
    api_base, health_url, port = _endpoint(model)

    async with _START_LOCK:
        if await _healthy(health_url):
            return {"status": "ready", "api_base": api_base, "already_running": True}

        if not MODEL_FILE.is_file():
            raise RuntimeError(f"Local model file is missing: {MODEL_FILE}")
        if not SERVER.is_file():
            raise RuntimeError(f"Local llama.cpp server is missing: {SERVER}")

        ROOT.joinpath("logs").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        existing_library_path = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = str(RUNTIME_DIR) + (
            os.pathsep + existing_library_path if existing_library_path else ""
        )
        context = os.environ.get("LLAMA_CTX_SIZE", str(model.get("context_window", 32768)))
        threads = os.environ.get("LLAMA_THREADS", "4")
        host = urlsplit(health_url).hostname or "127.0.0.1"

        with LOG_FILE.open("ab") as log:
            _SERVER_PROCESS = subprocess.Popen(
                [
                    str(SERVER), "--model", str(MODEL_FILE),
                    "--alias", model["id"],
                    "--ctx-size", context,
                    "--threads", threads,
                    "--host", host,
                    "--port", str(port),
                ],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        PID_FILE.write_text(f"{_SERVER_PROCESS.pid}\n", encoding="utf-8")

        for _ in range(240):
            if await _healthy(health_url):
                return {"status": "ready", "api_base": api_base, "already_running": False}
            if _SERVER_PROCESS.poll() is not None:
                tail = LOG_FILE.read_text(encoding="utf-8", errors="replace")[-3000:]
                raise RuntimeError("llama.cpp exited while loading LFM3. " + tail)
            await asyncio.sleep(0.5)

        raise RuntimeError(f"Timed out waiting for the local model server at {api_base}")


