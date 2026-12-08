"""Connect Asrār to the abliterated Qwen served from a Kaggle GPU.

The server side is scripts/kaggle/asrar_remote_qwen.ipynb. Its Cloudflare quick
tunnel gets a new URL every session, so the URL lives in .env
(REMOTE_QWEN_API_BASE), which overrides the placeholder saved in
config/models.json without touching the committed registry.

    venv/bin/python scripts/remote_model.py key            # create the shared API key (once)
    venv/bin/python scripts/remote_model.py url <URL>      # each Kaggle session
    venv/bin/python scripts/remote_model.py check          # re-test the saved endpoint
"""

import argparse
import asyncio
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from providers.configuration import ENV_PATH, setting  # noqa: E402

MODEL_KEY = "remote-qwen"
KEY_ENV = "REMOTE_QWEN_API_KEY"
BASE_ENV = "REMOTE_QWEN_API_BASE"


def write_env(name: str, value: str) -> None:
    """Set one .env variable in place, keeping every other line and 0600 permissions."""
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    pattern = re.compile(r"^\s*(?:export\s+)?" + re.escape(name) + r"\s*=")
    replaced = False
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{name}={value}"
            replaced = True
    if not replaced:
        lines.append(f"{name}={value}")
    mode = ENV_PATH.stat().st_mode & 0o777 if ENV_PATH.exists() else 0o600
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=ENV_PATH.parent, delete=False) as handle:
        handle.write("\n".join(lines) + "\n")
        temporary = Path(handle.name)
    os.chmod(temporary, mode)
    os.replace(temporary, ENV_PATH)


def normalize_url(raw: str) -> str:
    url = urlsplit(raw.strip())
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise SystemExit("Use the https:// tunnel URL printed by the Kaggle notebook (no credentials or query).")
    path = url.path.rstrip("/")
    if not path.endswith("/v1"):
        path += "/v1"
    return f"https://{url.netloc}{path}"


def cmd_key(rotate: bool) -> None:
    current = setting(KEY_ENV).strip()
    if current and not rotate:
        print(f"{KEY_ENV} is already set in .env. Its value (paste into Kaggle Secrets as {KEY_ENV}):")
        print(current)
        return
    value = secrets.token_hex(32)
    write_env(KEY_ENV, value)
    print(f"Saved a new {KEY_ENV} in .env. Add it in Kaggle: Add-ons -> Secrets -> {KEY_ENV} =")
    print(value)
    if rotate:
        print("Update the Kaggle secret too, then restart the notebook session.")


async def cmd_check() -> int:
    base = setting(BASE_ENV).strip()
    key = setting(KEY_ENV).strip()
    if not base:
        print(f"{BASE_ENV} is not set. Run: venv/bin/python scripts/remote_model.py url <tunnel URL>")
        return 1
    if not key:
        print(f"{KEY_ENV} is not set. Run: venv/bin/python scripts/remote_model.py key")
        return 1
    print(f"Endpoint: {base}")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10)) as client:
            anonymous = await client.get(f"{base}/models")
            authed = await client.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        print(f"Cannot reach the endpoint ({type(exc).__name__}). Is the Kaggle session still running,")
        print("and is this the URL from its latest output? Quick-tunnel URLs change every session.")
        return 1
    if anonymous.status_code == 200:
        print("WARNING: the endpoint answers without an API key. Stop the Kaggle session.")
        return 1
    if authed.status_code == 401:
        print(f"The server rejected the key. The Kaggle secret and {KEY_ENV} in .env differ.")
        return 1
    if authed.status_code != 200:
        print(f"Unexpected HTTP {authed.status_code} from the endpoint.")
        return 1
    served = [item.get("id") for item in authed.json().get("data", []) if isinstance(item, dict)]
    print(f"Reachable, key accepted. Served models: {', '.join(map(str, served)) or 'none listed'}")

    from core.registry import load_registry, test_model
    model = load_registry()["models"].get(MODEL_KEY)
    if not model:
        print(f"'{MODEL_KEY}' is not registered in config/models.json.")
        return 1
    if served and model["id"] not in served:
        print(f"Note: Asrār sends model id '{model['id']}', but the server lists {served}. "
              "Set MODEL_ALIAS in the notebook to match.")
    print("Running Asrār's connection test (completion + tool call + streamed tool result)...")
    result = await test_model(MODEL_KEY, timeout=60)
    print(f"{result['status']}: {result.get('message', '')}")
    return 0 if result.get("ready") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    key = commands.add_parser("key", help=f"create (or show) {KEY_ENV} for Kaggle Secrets")
    key.add_argument("--rotate", action="store_true", help="replace an existing key")
    url = commands.add_parser("url", help="save this session's tunnel URL, then check it")
    url.add_argument("url")
    commands.add_parser("check", help="check the saved endpoint and run Asrār's model test")
    args = parser.parse_args()

    if args.command == "key":
        cmd_key(args.rotate)
        return 0
    if args.command == "url":
        base = normalize_url(args.url)
        write_env(BASE_ENV, base)
        print(f"Saved {BASE_ENV}={base}")
    return asyncio.run(cmd_check())


if __name__ == "__main__":
    sys.exit(main())
