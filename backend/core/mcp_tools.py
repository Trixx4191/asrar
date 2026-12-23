"""On-demand MCP clients for stdio and remote transports."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import hashlib
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit, urlunsplit

from core.tool_catalog import ToolCatalog

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "mcp_servers.json"
if os.name == "nt":
    _data_root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
elif sys.platform == "darwin":
    _data_root = Path.home() / "Library" / "Application Support"
else:
    _data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    if not _data_root.is_absolute():
        _data_root = Path.home() / ".local" / "share"
AUTH_PATH = _data_root / "Asrar" / "mcp_auth"
_SERVER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
_ENV_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_logger = logging.getLogger("asrar.mcp")
_auth_flows: dict[str, dict] = {}
# Plugin servers that refused an unauthenticated connection in this process.
_needs_authorization: set[str] = set()


class MCPConfigurationError(ValueError):
    """The local MCP server configuration is invalid."""


class MCPMissingCredential(MCPConfigurationError):
    """A server's environment variable is not set yet (it is skipped, not fatal, when tasks connect)."""


class MCPAuthorizationError(RuntimeError):
    """An MCP server requires an explicit OAuth authorization."""


@dataclass
class ActiveTool:
    session: object
    server_name: str
    tool_name: str
    operation: str = "tool"


class MCPTokenStorage:
    """Small, permission-restricted storage implementing the MCP SDK token protocol."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise MCPConfigurationError("Stored MCP authorization data is unreadable.") from exc

    def _write(self, value: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            self.path.parent.chmod(0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=self.path.parent, delete=False,
            ) as handle:
                temporary = Path(handle.name)
                if os.name != "nt":
                    os.chmod(temporary, 0o600)
                json.dump(value, handle)
                handle.write("\n")
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        value = self._read().get("tokens")
        return OAuthToken.model_validate(value) if value else None

    async def set_tokens(self, tokens) -> None:
        value = self._read()
        value["tokens"] = tokens.model_dump(mode="json")
        self._write(value)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        value = self._read().get("client_info")
        return OAuthClientInformationFull.model_validate(value) if value else None

    async def set_client_info(self, client_info) -> None:
        value = self._read()
        value["client_info"] = client_info.model_dump(mode="json")
        self._write(value)

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)


def _auth_key(server_name: str) -> str:
    """Plugin servers share one sign-in per URL, so the same service in
    several plugins is authorized once."""
    if server_name in _read_config_document()["mcpServers"]:
        return server_name
    item = plugin_servers().get(server_name)
    config = (item or {}).get("config") or {}
    return f"url:{config['url']}" if config.get("url") else server_name


def _storage_for(auth_key: str) -> MCPTokenStorage:
    return MCPTokenStorage(AUTH_PATH / f"{hashlib.sha256(auth_key.encode()).hexdigest()}.json")


def _token_storage(server_name: str) -> MCPTokenStorage:
    try:
        server_name = _auth_key(server_name)
    except MCPConfigurationError:
        pass
    digest = hashlib.sha256(server_name.encode()).hexdigest()
    return MCPTokenStorage(AUTH_PATH / f"{digest}.json")


def _read_config_document(path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"mcpServers": {}}
    except OSError as exc:
        raise MCPConfigurationError(f"Cannot read {path}: {exc}") from exc
    if len(raw) > 65536:
        raise MCPConfigurationError("MCP configuration exceeds 64 KiB")
    try:
        config = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MCPConfigurationError(f"Invalid JSON in {path}: {exc.msg}") from exc
    if not isinstance(config, dict) or set(config) != {"mcpServers"}:
        raise MCPConfigurationError('MCP configuration must contain only an "mcpServers" object')
    if not isinstance(config["mcpServers"], dict):
        raise MCPConfigurationError('"mcpServers" must be an object')
    return config


def _write_config_document(config: dict, path: Path | None = None) -> None:
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(config, handle, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def list_server_configs(include_plugins: bool = False) -> list[dict]:
    """Return display-safe summaries without exposing arguments or secret values."""
    servers = _read_config_document()["mcpServers"]
    result = []
    for name, item in sorted(servers.items()):
        if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name) or not isinstance(item, dict):
            raise MCPConfigurationError("MCP configuration contains an invalid server entry")
        result.append({
            "name": name,
            "transport": item.get("transport", "stdio"),
            "url": _display_remote_url(item.get("url")),
            "auth": item.get("auth", "none"),
            "environment_keys": sorted(
                key for key in (item.get("env", {}) if isinstance(item.get("env", {}), dict) else {})
                if isinstance(key, str)
            ) + ([item["token_env"]] if isinstance(item.get("token_env"), str) else []),
        })
    if include_plugins:
        for key, item in sorted(plugin_servers().items()):
            if key in servers:
                continue
            config = item["config"] or {}
            result.append({
                "name": key, "transport": config.get("transport", "unknown"),
                "url": _display_remote_url(config.get("url")), "auth": config.get("auth", "none"),
                "environment_keys": [], "plugin": item["plugin"], "plugin_server": item["server"],
                "error": item["error"], "duplicate_of": item.get("duplicate_of"),
            })
    return result


def _display_remote_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise MCPConfigurationError("MCP configuration contains an invalid remote URL.") from exc
    if not hostname:
        raise MCPConfigurationError("MCP configuration contains an invalid remote URL.")
    authority = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        authority += f":{port}"
    return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))


def _validate_remote_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048:
        raise MCPConfigurationError("Remote MCP URL must be a valid HTTP(S) URL.")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        parsed.port
    except ValueError as exc:
        raise MCPConfigurationError("Remote MCP URL contains an invalid port.") from exc
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    if (
        parsed.scheme not in {"https", "http"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (parsed.scheme != "https" and hostname not in local_hosts)
    ):
        raise MCPConfigurationError("Remote MCP servers must use HTTPS (HTTP is allowed for localhost only).")
    return url


def add_server(
    name: str,
    command: str | None = None,
    args: list[str] | None = None,
    environment_keys: list[str] | None = None,
    cwd: str | None = None,
    *,
    transport: str = "stdio",
    url: str | None = None,
    auth: str = "none",
    token_env: str | None = None,
) -> None:
    if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name):
        raise MCPConfigurationError("Server name must use letters, numbers, underscores, or hyphens.")
    if transport not in {"stdio", "streamable_http", "sse"}:
        raise MCPConfigurationError("Transport must be stdio, streamable_http, or sse.")
    if auth not in {"none", "oauth", "bearer_env"}:
        raise MCPConfigurationError("Authentication must be none, oauth, or bearer_env.")
    item: dict = {"transport": transport, "auth": auth}
    if transport == "stdio":
        if not isinstance(command, str) or not command.strip():
            raise MCPConfigurationError("Server command cannot be empty.")
        args = [] if args is None else args
        environment_keys = [] if environment_keys is None else environment_keys
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise MCPConfigurationError("Server arguments must be a list of strings.")
        if not isinstance(environment_keys, list) or not all(
            isinstance(key, str) and _ENV_NAME.fullmatch(key) for key in environment_keys
        ):
            raise MCPConfigurationError("Environment entries must be valid variable names.")
        if len(set(environment_keys)) != len(environment_keys):
            raise MCPConfigurationError("Environment variable names must be unique.")
        if cwd is not None and not isinstance(cwd, str):
            raise MCPConfigurationError("Working directory must be a path string.")
        if cwd and not Path(cwd).expanduser().is_dir():
            raise MCPConfigurationError("Working directory must be an existing folder.")
        item.update({
            "command": command.strip(),
            "args": args,
            "env": {key: f"${{{key}}}" for key in environment_keys},
        })
        if cwd:
            item["cwd"] = str(Path(cwd).expanduser().resolve())
    else:
        item["url"] = _validate_remote_url(url or "")
        if auth == "bearer_env":
            if not isinstance(token_env, str) or not _ENV_NAME.fullmatch(token_env):
                raise MCPConfigurationError("Bearer authentication requires an environment variable name.")
            item["token_env"] = token_env
        elif token_env:
            raise MCPConfigurationError("A token environment variable is only used with bearer authentication.")
    config = _read_config_document()
    if name in config["mcpServers"]:
        raise FileExistsError(f"MCP server {name!r} already exists.")
    config["mcpServers"][name] = item
    _write_config_document(config)


def remove_server(name: str) -> None:
    config = _read_config_document()
    if name not in config["mcpServers"]:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    del config["mcpServers"][name]
    _write_config_document(config)
    flow = _auth_flows.pop(name, None)
    if flow and flow.get("task") and not flow["task"].done():
        flow["task"].cancel()
    _token_storage(name).delete()


def _read_servers(path: Path | None = None, *, skipped: list | None = None) -> dict[str, dict]:
    """Validated servers. With ``skipped``, a server whose credentials are not
    set yet is left out and listed there as (name, reason) instead of failing
    the whole configuration."""
    servers = _read_config_document(path)["mcpServers"]
    validated = {}
    for name, item in servers.items():
        try:
            validated[name] = _validate_server(name, item)
        except MCPMissingCredential as exc:
            if skipped is None:
                raise
            skipped.append((name, str(exc)))
    return validated


def _validate_server(name, item) -> dict:
    """One server entry, validated and resolved."""
    if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name) or not isinstance(item, dict):
        raise MCPConfigurationError("MCP configuration contains an invalid server entry")
    transport = item.get("transport", "stdio")
    auth = item.get("auth", "none")
    if transport not in {"stdio", "streamable_http", "sse"}:
        raise MCPConfigurationError(f"MCP server {name!r} has an unsupported transport")
    if auth not in {"none", "oauth", "bearer_env"}:
        raise MCPConfigurationError(f"MCP server {name!r} has an unsupported authentication method")
    allowed = (
        {"command", "args", "env", "cwd", "transport", "auth"}
        if transport == "stdio"
        else {"url", "transport", "auth", "token_env"}
    )
    if set(item) - allowed:
        raise MCPConfigurationError(f"MCP server {name!r} has unsupported fields")
    if transport == "stdio":
        if auth != "none":
            raise MCPConfigurationError(f"MCP server {name!r}: stdio does not use HTTP authentication")
        command = item.get("command")
        args = item.get("args", [])
        env = item.get("env", {})
        cwd = item.get("cwd")
        if not isinstance(command, str) or not command.strip():
            raise MCPConfigurationError(f"MCP server {name!r} needs a non-empty command")
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise MCPConfigurationError(f"MCP server {name!r} args must be a list of strings")
        if not isinstance(env, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in env.items()
        ):
            raise MCPConfigurationError(f"MCP server {name!r} env must contain string values")
        resolved_env = {}
        for key, value in env.items():
            match = _ENV_REFERENCE.fullmatch(value)
            if match:
                variable = match.group(1)
                if variable not in os.environ:
                    raise MCPMissingCredential(
                        f"MCP server {name!r} references unset environment variable {variable}"
                    )
                value = os.environ[variable]
            resolved_env[key] = value
        if cwd is not None and not isinstance(cwd, str):
            raise MCPConfigurationError(f"MCP server {name!r} cwd must be a path string")
        resolved_cwd = None
        if cwd:
            resolved_cwd = str(Path(cwd).expanduser().resolve())
            if not Path(resolved_cwd).is_dir():
                raise MCPConfigurationError(f"MCP server {name!r} cwd is not a directory")
        return {
            "transport": transport, "auth": auth, "command": command,
            "args": args, "env": resolved_env or None, "cwd": resolved_cwd,
        }

    url = _validate_remote_url(item.get("url", ""))
    headers = {}
    if auth == "bearer_env":
        token_env = item.get("token_env")
        if not isinstance(token_env, str) or not _ENV_NAME.fullmatch(token_env):
            raise MCPConfigurationError(f"MCP server {name!r} needs a valid token_env")
        token = os.environ.get(token_env)
        if not token:
            raise MCPMissingCredential(f"MCP server {name!r} references unset environment variable {token_env}")
        headers["Authorization"] = f"Bearer {token}"
    elif "token_env" in item:
        raise MCPConfigurationError(f"MCP server {name!r} token_env requires bearer_env authentication")
    return {"transport": transport, "auth": auth, "url": url, "headers": headers}


def _plugin_server_key(plugin_name: str, server_name: str) -> str:
    """Config key for a plugin's server: ``<plugin>_<server>``, at most 41 characters."""
    key = re.sub(r"[^A-Za-z0-9_-]", "_", f"{plugin_name}_{server_name}").strip("_-") or "plugin"
    if len(key) > 41 or not _SERVER_NAME.fullmatch(key):
        digest = hashlib.sha256(f"{plugin_name}/{server_name}".encode()).hexdigest()[:6]
        key = f"{key[:34].rstrip('_-')}_{digest}"
    return key


def _convert_plugin_server(plugin, name: str, raw: dict) -> dict:
    """Claude Code's .mcp.json entry → Asrār's validated server config."""
    from core import plugins as plugin_store

    def expand(value):
        return plugin_store.substitute(value, plugin, environment=True) if isinstance(value, str) else value

    def unresolved(value) -> list[str]:
        return plugin_store.unresolved_variables(value) if isinstance(value, str) else []

    kind = plugin_store._mcp_type(raw)
    if kind == "stdio":
        command = expand(raw.get("command"))
        args = [expand(arg) for arg in raw.get("args", []) if isinstance(arg, (str, int, float))]
        args = [str(arg) for arg in args]
        env = {str(k): str(expand(v)) for k, v in (raw.get("env") or {}).items() if isinstance(v, (str, int, float))}
        env.update({k: v for k, v in plugin_store.plugin_env(plugin).items() if k not in env})
        missing = [v for value in [command, *args, *env.values()] for v in unresolved(value)]
        if not isinstance(command, str) or not command.strip():
            raise MCPConfigurationError(f"plugin server {name!r} has no command")
        if missing:
            raise MCPConfigurationError(f"set the environment variable {missing[0]} to use this server")
        cwd = expand(raw.get("cwd")) if raw.get("cwd") else str(plugin.root)
        return {"transport": "stdio", "auth": "none", "command": command, "args": args,
                "env": env or None, "cwd": str(Path(cwd).expanduser().resolve())}
    url = expand(raw.get("url") or "")
    if not url:
        raise MCPConfigurationError(f"plugin server {name!r} has no URL configured")
    headers = {str(k): str(expand(v)) for k, v in (raw.get("headers") or {}).items() if isinstance(v, (str, int, float))}
    missing = [v for value in [url, *headers.values()] for v in unresolved(value)]
    if missing:
        raise MCPConfigurationError(f"set the environment variable {missing[0]} to use this server")
    url = _validate_remote_url(url)
    return {"transport": "sse" if kind == "sse" else "streamable_http",
            "auth": "headers" if headers else "auto", "url": url, "headers": headers,
            "plugin_oauth_client": bool(isinstance(raw.get("oauth"), dict) and raw["oauth"].get("clientId"))}


def _overrides_path() -> Path:
    from core import plugins as plugin_store
    return plugin_store.plugins_home() / "mcp_overrides.json"


def _read_overrides() -> dict:
    try:
        value = json.loads(_overrides_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _apply_saved_credentials(config: dict) -> dict:
    """An access token saved for a plugin server becomes its auth header."""
    if config.get("transport") == "stdio" or not config.get("url"):
        return config
    try:
        saved = _storage_for(f"url:{config['url']}")._read().get("static_header")
    except MCPConfigurationError:
        saved = None
    if isinstance(saved, dict) and saved.get("name") and saved.get("value"):
        return {**config, "auth": "headers", "headers": {**config.get("headers", {}), saved["name"]: saved["value"]},
                "saved_token": True}
    return config


def server_credentials(name: str) -> dict:
    """What has been set up for a plugin server, without secret values."""
    name = canonical_server(name)
    item = plugin_servers().get(name)
    if item is None:
        raise FileNotFoundError(f"MCP server {name!r} is not a plugin server.")
    config = item.get("config") or {}
    stored = _storage_for(_auth_key(name))._read() if config.get("url") else {}
    client = stored.get("client_info") if stored.get("custom_client") else None
    header = stored.get("static_header") or {}
    return {
        "server": name, "url": config.get("url"), "url_override": _read_overrides().get(name, {}).get("url"),
        "token": bool(header.get("value")), "token_header": header.get("name"),
        "client_id": (client or {}).get("client_id"),
        "redirect_uri": ((client or {}).get("redirect_uris") or [None])[0],
        "signed_in": bool(stored.get("tokens")),
    }


async def set_server_credentials(name: str, *, url: str | None = None, token: str | None = None,
                                 header: str = "Authorization", scheme: str = "Bearer",
                                 client_id: str | None = None, client_secret: str | None = None,
                                 port: int | None = None) -> dict:
    """Ways in for plugin servers that Asrār's own OAuth sign-in cannot open:
    a URL for servers the plugin left blank, a personal access token, or the
    user's own OAuth app (client ID, optional secret, fixed callback port)."""
    name = canonical_server(name)
    if name not in plugin_servers():
        raise FileNotFoundError(f"MCP server {name!r} is not a plugin server.")
    if url is not None:
        overrides = _read_overrides()
        if url.strip():
            overrides[name] = {"url": _validate_remote_url(url.strip())}
        else:
            overrides.pop(name, None)
        _overrides_path().parent.mkdir(parents=True, exist_ok=True)
        _overrides_path().write_text(json.dumps(overrides, indent=2), encoding="utf-8")
        _needs_authorization.discard(_auth_key(name))
    config = (plugin_servers().get(name) or {}).get("config") or {}
    if (token or client_id) and not config.get("url"):
        raise MCPConfigurationError("Set the server's URL first.")
    storage = _storage_for(_auth_key(name))
    if token is not None:
        value = storage._read()
        if token.strip():
            if not _ENV_NAME.fullmatch(header.replace("-", "_")):
                raise MCPConfigurationError("Header names may use letters, digits, - and _.")
            value["static_header"] = {"name": header, "value": f"{scheme} {token.strip()}".strip()}
        else:
            value.pop("static_header", None)
        storage._write(value)
    if client_id is not None:
        value = storage._read()
        if client_id.strip():
            port = int(port or 33418)
            if not 1024 <= port <= 65535:
                raise MCPConfigurationError("Choose a callback port between 1024 and 65535.")
            value["client_info"] = {
                "client_id": client_id.strip(), "client_secret": (client_secret or "").strip() or None,
                "redirect_uris": [f"http://127.0.0.1:{port}/oauth/callback"],
                "token_endpoint_auth_method": "client_secret_post" if (client_secret or "").strip() else "none",
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "client_name": "Asrar",
            }
            value["custom_client"] = True
        else:
            value.pop("client_info", None)
            value.pop("custom_client", None)
        value.pop("tokens", None)
        storage._write(value)
        _needs_authorization.discard(_auth_key(name))
    return server_credentials(name)


def plugin_servers() -> dict[str, dict]:
    """MCP servers from enabled plugins: key → {plugin, server, config | error}."""
    try:
        from core import plugins as plugin_store
        enabled = plugin_store.enabled_plugins()
    except Exception:
        _logger.warning("plugin MCP servers could not be read", exc_info=True)
        return {}
    found = {}
    seen: dict[str, str] = {}
    try:
        for name, item in _read_config_document()["mcpServers"].items():
            if isinstance(item, dict) and item.get("url"):
                seen[f"url:{item['url']}"] = name
    except MCPConfigurationError:
        pass
    overrides = _read_overrides()
    for plugin in enabled:
        for name, raw in plugin.mcp_servers.items():
            key = _plugin_server_key(plugin.name, name)
            item = {"plugin": plugin.id, "server": name, "config": None, "error": None, "duplicate_of": None}
            if overrides.get(key, {}).get("url"):
                raw = {**raw, "url": overrides[key]["url"]}
                raw.setdefault("type", "http")
            try:
                item["config"] = _apply_saved_credentials(_convert_plugin_server(plugin, name, raw))
            except MCPConfigurationError as exc:
                item["error"] = str(exc)
            # ${VAR:-default} placeholders that fell back to their default.
            known = {**os.environ, **plugin_store.stored_env(plugin)}
            item["unset_variables"] = sorted({
                match.group(1) for match in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*):-[^}]*\}", json.dumps(raw))
                if not known.get(match.group(1))
            })
            config = item["config"] or {}
            own_headers = config.get("headers") and not config.get("saved_token")
            identity = None if own_headers else (f"url:{config['url']}" if config.get("url")
                        else f"cmd:{config.get('command')}:{json.dumps(config.get('args'))}" if config else None)
            if identity and identity in seen:
                item["duplicate_of"] = seen[identity]
            elif identity:
                seen[identity] = key
            found[key] = item
    return found


def canonical_server(name: str) -> str:
    """A plugin server that repeats another server's URL is served by that one."""
    item = plugin_servers().get(name)
    return (item or {}).get("duplicate_of") or name


def _all_servers(skipped: list | None = None) -> dict[str, dict]:
    """User-configured servers plus usable servers from enabled plugins."""
    servers = _read_servers(skipped=skipped)
    for key, item in plugin_servers().items():
        if item["config"] is not None and key not in servers and not item.get("duplicate_of"):
            servers[key] = item["config"]
    return servers


def _exposed_name(server_name: str, tool_name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp_{server_name}_{tool_name}")
    if len(safe) <= 64:
        return safe
    suffix = hashlib.sha256(f"{server_name}\0{tool_name}".encode()).hexdigest()[:8]
    return f"{safe[:55]}_{suffix}"


def _tool_schema(server_name: str, tool) -> dict | None:
    name = getattr(tool, "name", None)
    if not isinstance(name, str) or not name:
        return None
    description = getattr(tool, "description", None) or f"Tool provided by MCP server {server_name}."
    parameters = getattr(tool, "inputSchema", None)
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        parameters = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": _exposed_name(server_name, name),
            "description": f"[MCP: {server_name}] {description}",
            "parameters": parameters,
        },
    }


def _utility_schema(server_name: str, operation: str) -> dict:
    descriptions = {
        "list_resources": "List resources available from this MCP server.",
        "list_resource_templates": "List URI templates for resources available from this MCP server.",
        "read_resource": "Read an MCP resource by its URI. Use a URI returned by list_resources.",
        "list_prompts": "List prompt templates available from this MCP server.",
        "get_prompt": "Render an MCP prompt template by name and string arguments.",
    }
    schemas = {
        "list_resources": {"type": "object", "properties": {"cursor": {"type": "string"}}},
        "list_resource_templates": {"type": "object", "properties": {"cursor": {"type": "string"}}},
        "read_resource": {
            "type": "object", "properties": {"uri": {"type": "string"}},
            "required": ["uri"],
        },
        "list_prompts": {"type": "object", "properties": {"cursor": {"type": "string"}}},
        "get_prompt": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "arguments": {"type": "object", "additionalProperties": {"type": "string"}},
            },
            "required": ["name"],
        },
    }
    return {
        "type": "function",
        "function": {
            "name": _exposed_name(server_name, operation),
            "description": f"[MCP: {server_name}] {descriptions[operation]}",
            "parameters": schemas[operation],
        },
    }


def _bounded(value: str, maximum: int = 100_000) -> str:
    if len(value) <= maximum:
        return value
    return value[:maximum] + "\n[Output truncated]"


async def _requires_authorization(config: dict) -> bool:
    """Ask a remote server whether it accepts a connection without credentials.

    A refused MCP session surfaces only when its task group closes, so plugin
    servers (which may or may not need OAuth) are probed with a plain request first."""
    import httpx
    headers = {"Accept": "application/json, text/event-stream", **(config.get("headers") or {})}
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            if config["transport"] == "sse":
                async with client.stream("GET", config["url"], headers=headers) as response:
                    return response.status_code in (401, 403)
            response = await client.post(config["url"], headers=headers, json={
                "jsonrpc": "2.0", "id": 0, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "Asrar", "version": "1"}},
            })
            return response.status_code in (401, 403)
    except httpx.HTTPError:
        return False


async def _open_session(
    stack: AsyncExitStack, config: dict, *, auth=None,
):
    from mcp import ClientSession, StdioServerParameters
    if config["transport"] == "stdio":
        from mcp.client.stdio import stdio_client
        params = StdioServerParameters(
            command=config["command"], args=config["args"],
            env=config["env"], cwd=config["cwd"],
        )
        read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
    elif config["transport"] == "streamable_http":
        from mcp.client.streamable_http import streamablehttp_client
        read_stream, write_stream, _ = await stack.enter_async_context(
            streamablehttp_client(config["url"], headers=config["headers"], auth=auth)
        )
    else:
        from mcp.client.sse import sse_client
        read_stream, write_stream = await stack.enter_async_context(
            sse_client(config["url"], headers=config["headers"], auth=auth)
        )
    return await stack.enter_async_context(ClientSession(read_stream, write_stream))


async def _oauth_provider(server_name: str, config: dict, *, interactive=False):
    from mcp.client.auth.oauth2 import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata

    storage = _token_storage(server_name)
    client_info = await storage.get_client_info()
    callback_server = None
    callback_result = asyncio.get_running_loop().create_future()
    if client_info and client_info.redirect_uris:
        redirect_uri = str(client_info.redirect_uris[0])
        parsed = urlsplit(redirect_uri)
        port = parsed.port
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.path != "/oauth/callback" or not port:
            raise MCPConfigurationError("Saved MCP OAuth redirect URI is invalid.")
    elif interactive:
        redirect_uri = ""
        port = 0
    else:
        raise MCPAuthorizationError("Authorize this MCP server on the MCP servers page before using it.")

    async def receive_callback(reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            parts = line.decode("ascii", "replace").strip().split(" ")
            target = parts[1] if len(parts) >= 2 and parts[0] == "GET" else ""
            parsed_target = urlsplit(target)
            query = parse_qs(parsed_target.query)
            if parsed_target.path != "/oauth/callback":
                status, body = "404 Not Found", "Not found"
            elif query.get("error"):
                callback_result.set_exception(MCPAuthorizationError("OAuth authorization was declined."))
                status, body = "400 Bad Request", "Authorization was not completed. You may close this tab."
            elif query.get("code") and query.get("state"):
                if not callback_result.done():
                    callback_result.set_result((query["code"][0], query["state"][0]))
                status, body = "200 OK", "Asrar authorization complete. You may close this tab."
            else:
                status, body = "400 Bad Request", "Invalid authorization response."
            encoded = body.encode()
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(encoded)}\r\nConnection: close\r\n\r\n".encode() + encoded
            )
            await writer.drain()
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    if interactive and not client_info:
        callback_server = await asyncio.start_server(receive_callback, "127.0.0.1", 0)
        port = callback_server.sockets[0].getsockname()[1]
        redirect_uri = f"http://127.0.0.1:{port}/oauth/callback"
    elif interactive:
        callback_server = await asyncio.start_server(receive_callback, "127.0.0.1", port)

    async def redirect_handler(url: str):
        flow = _auth_flows.get(server_name)
        if flow is not None:
            flow["authorization_url"] = url
            flow["status"] = "awaiting_authorization"
            if not flow["url_ready"].done():
                flow["url_ready"].set_result(url)
    async def callback_handler():
        if not interactive:
            raise MCPAuthorizationError("OAuth authorization is required; use Authorize on the MCP servers page.")
        return await asyncio.wait_for(callback_result, timeout=300)

    metadata = OAuthClientMetadata(
        redirect_uris=[redirect_uri],
        token_endpoint_auth_method="none",
        client_name="Asrar",
    )
    provider = OAuthClientProvider(
        server_url=config["url"],
        client_metadata=metadata,
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        timeout=300,
    )
    return provider, callback_server


async def connect_tools(state, stack: AsyncExitStack, *, server_name: str | None = None) -> None:
    """Connect configured servers, register tools/resources/prompts, retain sessions per task."""
    try:  # keys saved to .env since Asrār started (setup scripts add tokens there)
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except Exception:
        pass
    skipped: list = []
    servers = _all_servers(skipped)
    if server_name is not None:
        for name, reason in skipped:
            if name == server_name:
                raise MCPMissingCredential(reason)
        if server_name not in servers:
            raise MCPConfigurationError(f"MCP server {server_name!r} was not found.")
        servers = {server_name: servers[server_name]}
    else:
        for name, reason in skipped:
            state.mcp_status.append({"server": name, "status": "not_configured", "reason": reason})
        for key, item in plugin_servers().items():
            if item["error"]:
                state.mcp_status.append({"server": key, "status": "not_configured", "reason": item["error"]})
    if not servers:
        state.mcp_status.append({"server": None, "status": "not_configured"})
        return
    if find_spec("mcp") is None:
        exc = ImportError("mcp")
        raise RuntimeError("The MCP Python SDK is missing; install the project requirements.") from exc

    schemas, active_tools = [], {}
    seen_names = state.catalog.known_tool_names
    for current_name, config in servers.items():
        callback_server = None
        try:
            auth = None
            if config["auth"] == "oauth":
                if not await _token_storage(current_name).get_tokens():
                    raise MCPAuthorizationError("Authorize this MCP server on the MCP servers page before using it.")
                auth, callback_server = await _oauth_provider(current_name, config)
            elif config["auth"] == "bearer_env":
                if not config["headers"]:
                    raise MCPAuthorizationError("Set the configured bearer-token environment variable.")
            elif config["auth"] == "auto":
                # Plugin servers: use OAuth once authorized; until then try
                # without credentials, as Claude Code does.
                if await _token_storage(current_name).get_tokens():
                    auth, callback_server = await _oauth_provider(current_name, config)
                elif _auth_key(current_name) in _needs_authorization or await _requires_authorization(config):
                    _needs_authorization.add(_auth_key(current_name))
                    raise MCPAuthorizationError("Authorize this MCP server on the MCP servers page before using it.")
            session = await _open_session(stack, config, auth=auth)
            await asyncio.wait_for(session.initialize(), timeout=20)
            capabilities = session.get_server_capabilities()
            tool_count = 0
            if capabilities and capabilities.tools is not None:
                listed = await asyncio.wait_for(session.list_tools(), timeout=20)
                for tool in listed.tools:
                    schema = _tool_schema(current_name, tool)
                    if schema is None:
                        continue
                    exposed_name = schema["function"]["name"]
                    if exposed_name in seen_names:
                        continue
                    seen_names.add(exposed_name)
                    schemas.append(schema)
                    active_tools[exposed_name] = ActiveTool(session, current_name, tool.name)
                    tool_count += 1
            resources_available = bool(capabilities and capabilities.resources is not None)
            prompts_available = bool(capabilities and capabilities.prompts is not None)
            for capability, operations in (
                (getattr(capabilities, "resources", None),
                 ("list_resources", "read_resource", "list_resource_templates")),
                (getattr(capabilities, "prompts", None), ("list_prompts", "get_prompt")),
            ):
                if capability is None:
                    continue
                for name in operations:
                    schema = _utility_schema(current_name, name)
                    exposed_name = schema["function"]["name"]
                    if exposed_name in seen_names:
                        continue
                    seen_names.add(exposed_name)
                    schemas.append(schema)
                    active_tools[exposed_name] = ActiveTool(session, current_name, name, name)
            state.mcp_status.append({
                "server": current_name, "status": "connected", "tools": tool_count,
                "resources_available": resources_available,
                "prompts_available": prompts_available,
            })
        except MCPAuthorizationError as exc:
            state.mcp_status.append({
                "server": current_name, "status": "authorization_required",
                "reason": type(exc).__name__,
            })
        except Exception as exc:
            _logger.warning("MCP server %s unavailable (%s)", current_name, type(exc).__name__)
            state.mcp_status.append({
                "server": current_name, "status": "unavailable", "reason": type(exc).__name__,
            })
        finally:
            if callback_server is not None:
                callback_server.close()
                await callback_server.wait_closed()
    state.external_tools.update(active_tools)
    state.catalog.add_dynamic_tools("mcp", schemas)


def _format_content(content) -> str:
    lines = []
    for item in content or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            lines.append(text)
        elif getattr(item, "type", None) == "resource":
            embedded = getattr(item, "resource", None)
            embedded_text = getattr(embedded, "text", None)
            lines.append(embedded_text if isinstance(embedded_text, str) else "[Embedded binary resource omitted]")
        else:
            lines.append(f"[MCP {getattr(item, 'type', 'content')} content omitted]")
    return "\n".join(lines)


async def call_tool(active: ActiveTool, arguments: dict) -> str:
    if active.operation == "tool":
        result = await active.session.call_tool(active.tool_name, arguments)
        output = _format_content(getattr(result, "content", []))
        structured = getattr(result, "structuredContent", None)
        if structured is not None and not output:
            output = json.dumps(structured, ensure_ascii=False, default=str)
        output = output or "(MCP tool returned no content)"
        if getattr(result, "isError", False):
            output = f"Error: MCP tool {active.server_name}/{active.tool_name} failed:\n{output}"
        return _bounded(output)
    if active.operation == "list_resources":
        result = await active.session.list_resources(cursor=arguments.get("cursor"))
        resources = [{
            "name": item.name, "uri": str(item.uri), "description": item.description,
            "mimeType": item.mimeType,
        } for item in result.resources]
        return _bounded(json.dumps(
            {"resources": resources, "nextCursor": result.nextCursor}, ensure_ascii=False,
        ))
    if active.operation == "list_resource_templates":
        result = await active.session.list_resource_templates(cursor=arguments.get("cursor"))
        templates = [{
            "name": item.name, "uriTemplate": item.uriTemplate,
            "description": item.description, "mimeType": item.mimeType,
        } for item in result.resourceTemplates]
        return _bounded(json.dumps(
            {"resourceTemplates": templates, "nextCursor": result.nextCursor}, ensure_ascii=False,
        ))
    if active.operation == "read_resource":
        from pydantic import AnyUrl
        result = await active.session.read_resource(AnyUrl(arguments["uri"]))
        rendered = []
        for item in result.contents:
            text = getattr(item, "text", None)
            if isinstance(text, str):
                rendered.append(text)
            else:
                rendered.append(f"[Binary resource omitted; MIME type: {getattr(item, 'mimeType', 'unknown')}]")
        return _bounded("\n".join(rendered))
    if active.operation == "list_prompts":
        result = await active.session.list_prompts(cursor=arguments.get("cursor"))
        prompts = [{
            "name": item.name, "description": item.description,
            "arguments": [
                {"name": arg.name, "required": arg.required, "description": arg.description}
                for arg in item.arguments or []
            ],
        } for item in result.prompts]
        return _bounded(json.dumps(
            {"prompts": prompts, "nextCursor": result.nextCursor}, ensure_ascii=False,
        ))
    if active.operation == "get_prompt":
        result = await active.session.get_prompt(arguments["name"], arguments.get("arguments"))
        return _bounded("\n".join(
            _format_content(message.content) for message in result.messages
        ))
    raise ValueError(f"Unknown MCP operation: {active.operation}")


async def test_server(name: str) -> dict:
    name = canonical_server(name)
    skipped: list = []
    servers = _all_servers(skipped)
    for skipped_name, reason in skipped:
        if skipped_name == name:
            return {"status": "not_configured", "reason": reason, "tools": [],
                    "resources_available": False, "prompts_available": False}
    if name not in servers:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    state = SimpleNamespace(catalog=ToolCatalog([]), external_tools={}, mcp_status=[])
    try:
        async with AsyncExitStack() as stack:
            await connect_tools(state, stack, server_name=name)
    except BaseExceptionGroup as group:  # a transport task failed while closing
        _logger.warning("MCP server %s test failed (%s)", name, type(group.exceptions[0]).__name__)
        if not any(item.get("server") == name for item in state.mcp_status):
            state.mcp_status.append({"server": name, "status": "unavailable",
                                     "reason": type(group.exceptions[0]).__name__})
    status = next((item for item in state.mcp_status if item.get("server") == name), None)
    if status is None:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    return {
        "status": status["status"], "reason": status.get("reason"),
        "tools": sorted(
            tool.tool_name for tool in state.external_tools.values()
            if tool.operation == "tool"
        ),
        "resources_available": status.get("resources_available", False),
        "prompts_available": status.get("prompts_available", False),
    }


async def authorize_server(name: str) -> dict:
    name = canonical_server(name)
    config = _all_servers().get(name)
    if config is None:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    if config["auth"] not in {"oauth", "auto"}:
        raise MCPConfigurationError("OAuth authorization is only available for OAuth-configured servers.")
    current = _auth_flows.get(name)
    if current and current["status"] in {"pending", "awaiting_authorization"}:
        return {"status": current["status"]}
    flow = {
        "status": "pending", "authorization_url": None, "reason": None,
        "url_ready": asyncio.get_running_loop().create_future(),
    }
    _auth_flows[name] = flow
    flow["task"] = asyncio.create_task(_run_authorization(name, config, flow))
    done, _ = await asyncio.wait(
        {flow["task"], flow["url_ready"]},
        timeout=15,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if flow["url_ready"] in done:
        return {"status": flow["status"], "authorization_url": flow["authorization_url"]}
    return {"status": flow["status"], "authorization_url": None}


async def _run_authorization(name: str, config: dict, flow: dict) -> None:
    callback_server = None
    try:
        auth, callback_server = await _oauth_provider(name, config, interactive=True)
        async with AsyncExitStack() as stack:
            session = await _open_session(stack, config, auth=auth)
            await asyncio.wait_for(session.initialize(), timeout=300)
            capabilities = session.get_server_capabilities()
            if capabilities and capabilities.tools is not None:
                await asyncio.wait_for(session.list_tools(), timeout=20)
        if await _token_storage(name).get_tokens():
            flow["status"] = "authorized"
            _needs_authorization.discard(_auth_key(name))
        else:
            flow["status"] = "not_authorized"
            flow["reason"] = "The MCP server did not issue OAuth credentials."
    except asyncio.CancelledError:
        flow["status"] = "cancelled"
        raise
    except Exception as exc:
        flow["status"] = "error"
        flow["reason"] = type(exc).__name__
        _logger.warning("MCP OAuth authorization for %s failed (%s)", name, type(exc).__name__)
    finally:
        if callback_server is not None:
            callback_server.close()
            await callback_server.wait_closed()


async def authorization_status(name: str) -> dict:
    name = canonical_server(name)
    config = _all_servers().get(name)
    if config is None:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    flow = _auth_flows.get(name)
    if flow:
        return {
            "status": flow["status"],
            "authorization_url": flow.get("authorization_url"),
            "reason": flow.get("reason"),
        }
    if config["auth"] in {"oauth", "auto"} and await _token_storage(name).get_tokens():
        return {"status": "authorized", "authorization_url": None, "reason": None}
    return {"status": "not_authorized", "authorization_url": None, "reason": None}


def cancel_authorization(name: str) -> None:
    name = canonical_server(name)
    flow = _auth_flows.get(name)
    if flow is None:
        return
    task = flow.get("task")
    if task and not task.done():
        task.cancel()
    flow["status"] = "cancelled"


def revoke_authorization(name: str) -> None:
    name = canonical_server(name)
    _token_storage(name).delete()
    _auth_flows.pop(name, None)
