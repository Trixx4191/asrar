"""Can each plugin actually run here? Checks MCP servers and hook programs.

Statuses for an MCP server:

    ready              connects without credentials, or is signed in
    needs_sign_in      refuses anonymous access; Asrār can run its OAuth sign-in
    sign_in_blocked    refuses anonymous access and allows no app registration
                       (it only accepts pre-registered clients, such as Claude's)
    needs_setup        needs a URL or environment variable that is not set
    needs_program      its command is not installed
    program_found      local server whose command is installed (start it with Test)
    unreachable        the server did not answer
    shared             same URL as another server; that one is used
    token_rejected     an access token is saved but the server refused it

Nothing here signs in or starts a local server; remote servers get one
anonymous request each, as any MCP client sends when it connects.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

from core import plugins

PROBE_TIMEOUT = 12
CACHE_SECONDS = 300
_cache: dict[str, tuple[float, dict]] = {}

STATUS_LABELS = {
    "ready": "Ready", "needs_sign_in": "Needs sign-in", "sign_in_blocked": "Sign-in not available",
    "needs_setup": "Needs setup", "needs_program": "Program missing", "program_found": "Installed",
    "unreachable": "Unreachable", "shared": "Shared", "token_rejected": "Token refused",
}


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _resource_metadata_url(header: str) -> str | None:
    match = re.search(r'resource_metadata="([^"]+)"', header or "")
    return match.group(1) if match else None


async def _get_json(client, url: str) -> dict | None:
    try:
        response = await client.get(url, headers={"Accept": "application/json"})
    except Exception:
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def _oauth_registration(client, url: str, www_authenticate: str) -> tuple[bool, str | None]:
    """Follow MCP's discovery: protected-resource metadata → authorization
    server metadata → is there a registration_endpoint (dynamic registration)?"""
    path = urlsplit(url).path.rstrip("/")
    candidates = [_resource_metadata_url(www_authenticate)] if _resource_metadata_url(www_authenticate) else []
    candidates += [f"{_origin(url)}/.well-known/oauth-protected-resource{path}",
                   f"{_origin(url)}/.well-known/oauth-protected-resource"]
    servers: list[str] = []
    for candidate in dict.fromkeys(candidates):
        resource = await _get_json(client, candidate)
        if resource and isinstance(resource.get("authorization_servers"), list):
            servers = [s for s in resource["authorization_servers"] if isinstance(s, str)]
            break
    if not servers:
        servers = [_origin(url)]  # older servers host their own metadata
    for issuer in servers:
        issuer_path = urlsplit(issuer).path.rstrip("/")
        base = _origin(issuer)
        for meta_url in (f"{base}/.well-known/oauth-authorization-server{issuer_path}",
                         f"{base}/.well-known/openid-configuration{issuer_path}",
                         f"{base}/.well-known/oauth-authorization-server",
                         f"{issuer.rstrip('/')}/.well-known/openid-configuration"):
            metadata = await _get_json(client, meta_url)
            if metadata and metadata.get("authorization_endpoint"):
                return bool(metadata.get("registration_endpoint")), issuer
    return False, None


async def probe_remote(url: str, transport: str, headers: dict | None = None) -> dict:
    """One anonymous MCP request; classifies the server's answer."""
    cache_key = f"{transport}:{url}:{sorted((headers or {}).items())}"
    cached = _cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return dict(cached[1])
    import httpx
    result: dict
    request_headers = {"Accept": "application/json, text/event-stream", **(headers or {})}
    try:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT, follow_redirects=True) as client:
            if transport == "sse":
                async with client.stream("GET", url, headers=request_headers) as response:
                    status, www = response.status_code, response.headers.get("www-authenticate", "")
            else:
                response = await client.post(url, headers=request_headers, json={
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "Asrar", "version": "1"}},
                })
                status, www = response.status_code, response.headers.get("www-authenticate", "")
            if status in (401, 403):
                can_register, issuer = await _oauth_registration(client, url, www)
                if can_register:
                    result = {"status": "needs_sign_in", "detail": f"Sign in with {urlsplit(issuer or url).hostname}."}
                elif issuer:
                    result = {"status": "sign_in_blocked",
                              "detail": "Only accepts apps registered with it in advance. Paste an access token, or add your own app."}
                else:
                    result = {"status": "sign_in_blocked",
                              "detail": f"The server refused access (HTTP {status}) and publishes no OAuth sign-in. It may need an API key header."}
            elif status < 400 or status in (400, 405, 406, 415, 422):
                # It answered as a server; odd status codes are protocol details.
                result = {"status": "ready", "detail": "Connects without credentials."}
            elif status == 404:
                result = {"status": "unreachable", "detail": "The URL was not found (HTTP 404)."}
            else:
                result = {"status": "unreachable", "detail": f"The server answered HTTP {status}."}
    except httpx.TimeoutException:
        result = {"status": "unreachable", "detail": "The server did not answer in time."}
    except httpx.HTTPError as exc:
        result = {"status": "unreachable", "detail": f"Could not connect ({type(exc).__name__})."}
    _cache[cache_key] = (time.monotonic(), dict(result))
    return result


async def check_server(key: str, item: dict) -> dict:
    from core import mcp_tools
    row = {"key": key, "server": item["server"], "plugin": item["plugin"],
           "duplicate_of": item.get("duplicate_of")}
    config = item.get("config")
    if item.get("error") or not config:
        variables = re.findall(r"environment variable (\w+)", item.get("error") or "")
        return {**row, "status": "needs_setup", "variables": variables,
                "missing_url": "no URL" in (item.get("error") or ""),
                "detail": item.get("error") or "Not configured."}
    row["transport"] = config["transport"]
    row["url"] = config.get("url")
    if config["transport"] == "stdio":
        command = config["command"]
        found = shutil.which(command) or (Path(command).is_file() and command)
        if not found:
            return {**row, "status": "needs_program", "command": command,
                    "detail": f"Install {Path(command).name} to run this server."}
        return {**row, "status": "program_found", "command": command,
                "detail": f"Runs {Path(command).name} {' '.join(config.get('args') or [])}".strip()}
    if item.get("duplicate_of"):
        target = item["duplicate_of"]
        signed_in = bool(await mcp_tools._token_storage(target).get_tokens())
        return {**row, "status": "shared", "detail": f"Same server as {target}; one sign-in covers both.",
                "signed_in": signed_in}
    if config["auth"] in {"oauth", "auto"} and await mcp_tools._token_storage(key).get_tokens():
        return {**row, "status": "ready", "detail": "Signed in.", "signed_in": True}
    result = await probe_remote(config["url"], config["transport"], config.get("headers"))
    if result["status"] == "unreachable" and item.get("unset_variables"):
        names = ", ".join(item["unset_variables"])
        return {**row, "status": "needs_setup", "variables": item["unset_variables"],
                "detail": f"Set {names}; until then the plugin's placeholder address is used."}
    if result["status"] == "unreachable" and urlsplit(config["url"]).hostname in {"127.0.0.1", "localhost"}:
        return {**row, **result, "detail": "Runs on this computer: start the plugin's local server first."}
    if config.get("saved_token"):
        if result["status"] in {"needs_sign_in", "sign_in_blocked"}:
            return {**row, "status": "token_rejected", "detail": "The server refused the saved access token."}
        if result["status"] == "ready":
            return {**row, **result, "detail": "Connects with your access token."}
    stored = mcp_tools._storage_for(mcp_tools._auth_key(key))._read()
    if stored.get("custom_client") and result["status"] in {"needs_sign_in", "sign_in_blocked"}:
        return {**row, "status": "needs_sign_in", "detail": "Sign in with your own OAuth app."}
    if result["status"] == "needs_sign_in" and config.get("plugin_oauth_client"):
        result = {**result, "detail": result["detail"] + " The plugin names its own app ID, which may only work in Claude."}
    return {**row, **result}


_SCRIPT = re.compile(r"(/[^\s\"']+\.(?:py|sh|js|mjs|cjs|ts|rb))")


def check_hooks(plugin: plugins.Plugin) -> list[dict]:
    """Programs and files a plugin's hook commands need."""
    rows = []
    for event, groups in plugin.hooks.items():
        for group in groups:
            for hook in group.get("hooks", []):
                if not isinstance(hook, dict) or hook.get("type", "command") != "command":
                    continue
                command = plugins.substitute(str(hook.get("command") or ""), plugin)
                args = hook.get("args")
                try:
                    words = [command, *map(str, args)] if isinstance(args, list) else shlex.split(command)
                except ValueError:
                    words = command.split()
                shell_words = {"exec", "command", "nohup", "env", "time", "builtin", "sudo"}
                program = next((w for w in words if "=" not in w.split("/")[0] and w not in shell_words), "") if words else ""
                problems = []
                if program and not (shutil.which(program) or Path(program).is_file()):
                    problems.append(f"{Path(program).name} is not installed")
                for script in _SCRIPT.findall(" ".join(words)):
                    if script.startswith(str(plugin.root)) and not Path(script).exists():
                        problems.append(f"{Path(script).name} is missing from the plugin")
                rows.append({"event": event, "command": hook.get("command"), "program": Path(program).name,
                             "ok": not problems, "problems": problems})
    return rows


async def check_plugin(plugin: plugins.Plugin, *, semaphore: asyncio.Semaphore | None = None) -> dict:
    from core import mcp_tools
    semaphore = semaphore or asyncio.Semaphore(8)
    servers = []
    if plugin.enabled:
        items = {key: item for key, item in mcp_tools.plugin_servers().items() if item["plugin"] == plugin.id}
    else:  # not enabled yet: convert its servers directly
        items = {}
        for name, raw in plugin.mcp_servers.items():
            key = mcp_tools._plugin_server_key(plugin.name, name)
            item = {"plugin": plugin.id, "server": name, "config": None, "error": None}
            try:
                item["config"] = mcp_tools._convert_plugin_server(plugin, name, raw)
            except mcp_tools.MCPConfigurationError as exc:
                item["error"] = str(exc)
            items[key] = item

    async def one(key, item):
        async with semaphore:
            return await check_server(key, item)

    servers = list(await asyncio.gather(*(one(k, v) for k, v in items.items())))
    hooks = check_hooks(plugin)
    problems = list(plugin.errors)
    problems += [f"{row['event']} hook: {p}" for row in hooks for p in row["problems"]]
    counts: dict[str, int] = {}
    for server in servers:
        counts[server["status"]] = counts.get(server["status"], 0) + 1
    if problems:
        overall = "problem"
    elif counts.get("needs_program") or counts.get("needs_setup"):
        overall = "needs_setup"
    elif counts.get("needs_sign_in"):
        overall = "needs_sign_in"
    else:
        overall = "ready"
    return {"id": plugin.id, "enabled": plugin.enabled, "overall": overall, "servers": servers,
            "hooks": hooks, "problems": problems, "server_counts": counts,
            "skills": len(plugin.skills), "agents": len(plugin.agents), "unsupported": plugin.unsupported}


async def check_all(only_enabled: bool = False, concurrency: int = 16) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)
    targets = [p for p in plugins.load_all() if p.enabled or not only_enabled]
    return list(await asyncio.gather(*(check_plugin(p, semaphore=semaphore) for p in targets)))
