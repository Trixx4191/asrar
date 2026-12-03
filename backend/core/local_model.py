"""On-demand lifecycle for Asrar's bundled local model server."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import httpx


ROOT = Path(__file__).resolve().parents[2]
LOCAL_MODELS = {
    "local-lfm3-1.7b": ROOT / "models" / "lfm3-1.7b" / "LFM3-1.7B-Q4_K_M.gguf",
    "local-qwen25-coder-7b-abliterated": (
        ROOT / "models" / "models" / "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf"
    ),
}
CPU_RUNTIME_DIR = ROOT / "bin" / "llama.cpp"
VULKAN_RUNTIME_DIR = ROOT / "bin" / "llama.cpp-vulkan"
LOG_FILE = ROOT / "logs" / "asrar-local-model.log"
PID_FILE = ROOT / "logs" / "asrar-local-model.pid"

_START_LOCK = asyncio.Lock()
_SERVER_PROCESS: subprocess.Popen | None = None


def _default_context_size(model: dict, *, total_memory_bytes: int | None = None) -> int:
    if total_memory_bytes is None:
        try:
            total_memory_bytes = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (AttributeError, OSError, ValueError):
            total_memory_bytes = 0

    gib = 1024**3
    if total_memory_bytes <= 0 or total_memory_bytes <= 8 * gib:
        context_size = 4096
    elif total_memory_bytes <= 16 * gib:
        context_size = 8192
    elif total_memory_bytes <= 32 * gib:
        context_size = 16384
    else:
        context_size = 32768
    return min(context_size, int(model.get("context_window", 32768)))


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


async def _served_model(api_base: str) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(api_base.rstrip("/") + "/models")
        response.raise_for_status()
        models = response.json().get("data", [])
        return models[0].get("id") if models else None
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return None


async def _stop_managed_server() -> None:
    """Stop only the llama-server process recorded by Asrar and using a local GGUF."""
    global _SERVER_PROCESS
    process = _SERVER_PROCESS
    if process is not None and process.poll() is not None:
        PID_FILE.unlink(missing_ok=True)
        _SERVER_PROCESS = None
        process = None
    pid = process.pid if process else None
    if pid is None:
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            raise RuntimeError("Another local model is responding, but Asrar cannot identify its process safely")
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        PID_FILE.unlink(missing_ok=True)
        _SERVER_PROCESS = None
        return
    if "llama-server" not in args or str(ROOT / "models") not in args:
        raise RuntimeError("A different process is using the local-model port; leaving it untouched")
    try:
        os.kill(pid, 15)
    except ProcessLookupError:
        pass
    for _ in range(60):
        if process is not None and process.poll() is not None:
            PID_FILE.unlink(missing_ok=True)
            _SERVER_PROCESS = None
            return
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            PID_FILE.unlink(missing_ok=True)
            _SERVER_PROCESS = None
            return
        await asyncio.sleep(0.25)
    raise RuntimeError(f"The previous local model server (PID {pid}) did not stop cleanly")


def _managed_server_key() -> str | None:
    process = _SERVER_PROCESS
    if process is not None and process.poll() is not None:
        PID_FILE.unlink(missing_ok=True)
        return None
    try:
        pid = process.pid if process is not None else int(PID_FILE.read_text(encoding="utf-8").strip())
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return None
    if not any(b"llama-server" in arg for arg in args):
        return None
    for key, model_file in LOCAL_MODELS.items():
        if os.fsencode(model_file) in args:
            return key
    return None


async def local_model_status() -> dict:
    model_key = _managed_server_key()
    return {"running": model_key is not None, "model_key": model_key}


async def stop_local_model() -> dict:
    async with _START_LOCK:
        model_key = _managed_server_key()
        if model_key is None:
            return {"status": "stopped", "already_stopped": True}
        await _stop_managed_server()
        return {"status": "stopped", "model_key": model_key}


def _runtime_options() -> list[tuple[Path, list[str]]]:
    """Prefer Asrar's Vulkan build when a Vulkan device is visible; retain CPU fallback."""
    options: list[tuple[Path, list[str]]] = []
    vulkan_server = VULKAN_RUNTIME_DIR / "llama-server"
    if vulkan_server.is_file():
        env = os.environ.copy()
        existing_library_path = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = str(VULKAN_RUNTIME_DIR) + (
            os.pathsep + existing_library_path if existing_library_path else ""
        )
        try:
            probe = subprocess.run(
                [str(vulkan_server), "--list-devices"],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
            )
            if probe.returncode == 0 and "Vulkan0:" in probe.stdout:
                # Explicit layer counts conflict with fitting; Vega 8 reports shared RAM as VRAM.
                is_vega8 = "Vega 8" in probe.stdout or "RAVEN" in probe.stdout.upper()
                gpu_layers = os.environ.get("LLAMA_GPU_LAYERS")
                if gpu_layers:
                    layer_args = ["--n-gpu-layers", gpu_layers, "--fit", "off"]
                elif is_vega8:
                    layer_args = ["--n-gpu-layers", "8", "--fit", "off"]
                else:
                    layer_args = []
                batch_size = os.environ.get("LLAMA_BATCH_SIZE", "512" if is_vega8 else None)
                ubatch_size = os.environ.get("LLAMA_UBATCH_SIZE", "128" if is_vega8 else None)
                batch_args = []
                if batch_size:
                    batch_args.extend(["--batch-size", batch_size])
                if ubatch_size:
                    batch_args.extend(["--ubatch-size", ubatch_size])
                options.append((VULKAN_RUNTIME_DIR, [
                    *layer_args,
                    *batch_args,
                    "--device", os.environ.get("LLAMA_GPU_DEVICE", "Vulkan0"),
                    "--flash-attn", os.environ.get("LLAMA_FLASH_ATTN", "off"),
                ]))
        except (OSError, subprocess.SubprocessError):
            pass

    options.append((CPU_RUNTIME_DIR, []))
    return options


async def start_local_model(key: str, model: dict) -> dict:
    """Start the selected bundled local model, swapping Asrar's single model server."""
    global _SERVER_PROCESS

    model_file = LOCAL_MODELS.get(key)
    if model_file is None or model.get("provider") != "local-llama":
        raise ValueError(f"Model '{key}' is not a bundled Asrar local model")
    api_base, health_url, port = _endpoint(model)
    if not model_file.is_file():
        raise RuntimeError(f"Local model file is missing: {model_file}")

    async with _START_LOCK:
        if await _healthy(health_url):
            served = await _served_model(api_base)
            if served == model["id"]:
                return {"status": "ready", "api_base": api_base, "already_running": True}
            await _stop_managed_server()

        ROOT.joinpath("logs").mkdir(parents=True, exist_ok=True)
        context = os.environ.get("LLAMA_CTX_SIZE", str(_default_context_size(model)))
        threads = os.environ.get("LLAMA_THREADS", "4")
        host = urlsplit(health_url).hostname or "127.0.0.1"
        failures = []
        for runtime_dir, runtime_args in _runtime_options():
            server = runtime_dir / "llama-server"
            if not server.is_file():
                failures.append(f"Missing local llama.cpp server: {server}")
                continue

            env = os.environ.copy()
            existing_library_path = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = str(runtime_dir) + (
                os.pathsep + existing_library_path if existing_library_path else ""
            )
            command = [
                str(server), "--model", str(model_file),
                "--alias", model["id"],
                "--ctx-size", context,
                "--threads", threads,
                "--parallel", os.environ.get("LLAMA_PARALLEL", "1"),
                *runtime_args,
                "--host", host,
                "--port", str(port),
            ]
            with LOG_FILE.open("ab") as log:
                _SERVER_PROCESS = subprocess.Popen(
                    command,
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
                    failures.append(
                        f"{runtime_dir.name} exited during startup: "
                        + LOG_FILE.read_text(encoding="utf-8", errors="replace")[-1500:]
                    )
                    PID_FILE.unlink(missing_ok=True)
                    break
                await asyncio.sleep(0.5)
            else:
                raise RuntimeError(f"Timed out waiting for the local model server at {api_base}")

        raise RuntimeError("No local llama.cpp runtime could start the selected model. " + "\n".join(failures))


