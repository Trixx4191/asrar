"""On-demand MCP stdio clients for the shared native tool loop."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

from core.tool_catalog import ToolCatalog

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "mcp_servers.json"
_SERVER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
_ENV_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_logger = logging.getLogger("asrar.mcp")


class MCPConfigurationError(ValueError):
    """The local MCP server configuration is invalid."""


@dataclass
class ActiveTool:
    session: object
    server_name: str
    tool_name: str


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
    servers = config["mcpServers"]
    if not isinstance(servers, dict):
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


def list_server_configs() -> list[dict]:
    """Return display-safe summaries without exposing command arguments or env values."""
    servers = _read_config_document()["mcpServers"]
    result = []
    for name, item in sorted(servers.items()):
        if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name) or not isinstance(item, dict):
            raise MCPConfigurationError("MCP configuration contains an invalid server entry")
        env = item.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(key, str) for key in env):
            raise MCPConfigurationError(f"MCP server {name!r} has an invalid env object")
        result.append({"name": name, "environment_keys": sorted(env)})
    return result


def add_server(
    name: str, command: str, args: list[str], environment_keys: list[str], cwd: str | None = None,
) -> None:
    if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name):
        raise MCPConfigurationError("Server name must use letters, numbers, underscores, or hyphens.")
    if not isinstance(command, str) or not command.strip():
        raise MCPConfigurationError("Server command cannot be empty.")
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

    config = _read_config_document()
    servers = config["mcpServers"]
    if name in servers:
        raise FileExistsError(f"MCP server {name!r} already exists.")
    item = {
        "command": command.strip(),
        "args": args,
        "env": {key: f"${{{key}}}" for key in environment_keys},
    }
    if cwd:
        item["cwd"] = str(Path(cwd).expanduser().resolve())
    servers[name] = item
    _write_config_document(config)


def remove_server(name: str) -> None:
    config = _read_config_document()
    if name not in config["mcpServers"]:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    del config["mcpServers"][name]
    _write_config_document(config)


async def test_server(name: str) -> dict:
    if name not in _read_servers():
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    state = SimpleNamespace(catalog=ToolCatalog([]), external_tools={}, mcp_status=[])
    async with AsyncExitStack() as stack:
        await connect_tools(state, stack, server_name=name)
    status = next((item for item in state.mcp_status if item.get("server") == name), None)
    if status is None:
        raise FileNotFoundError(f"MCP server {name!r} was not found.")
    return {
        "status": status["status"],
        "reason": status.get("reason"),
        "tools": sorted(tool.tool_name for tool in state.external_tools.values()),
    }


def _read_servers(path: Path | None = None) -> dict[str, dict]:
    servers = _read_config_document(path)["mcpServers"]

    validated = {}
    for name, item in servers.items():
        if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name):
            raise MCPConfigurationError(f"Invalid MCP server name: {name!r}")
        if not isinstance(item, dict):
            raise MCPConfigurationError(f"MCP server {name!r} must be an object")
        unknown = set(item) - {"command", "args", "env", "cwd"}
        if unknown:
            raise MCPConfigurationError(f"MCP server {name!r} has unsupported fields: {', '.join(sorted(unknown))}")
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
                    raise MCPConfigurationError(
                        f"MCP server {name!r} references unset environment variable {variable}"
                    )
                value = os.environ[variable]
            resolved_env[key] = value
        if cwd is not None and not isinstance(cwd, str):
            raise MCPConfigurationError(f"MCP server {name!r} cwd must be a path string")
        resolved_cwd = None
        if cwd:
            resolved_cwd = str((ROOT / cwd).expanduser().resolve() if not Path(cwd).expanduser().is_absolute()
                               else Path(cwd).expanduser().resolve())
            if not Path(resolved_cwd).is_dir():
                raise MCPConfigurationError(f"MCP server {name!r} cwd is not a directory")
        validated[name] = {
            "command": command,
            "args": args,
            "env": resolved_env or None,
            "cwd": resolved_cwd,
        }
    return validated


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


async def connect_tools(
    state, stack: AsyncExitStack, *, server_name: str | None = None,
) -> None:
    """Connect configured servers, register their schemas, and retain sessions for this task."""
    servers = _read_servers()
    if server_name is not None:
        if server_name not in servers:
            raise MCPConfigurationError(f"MCP server {server_name!r} was not found.")
        servers = {server_name: servers[server_name]}
    if not servers:
        state.mcp_status.append({"server": None, "status": "not_configured"})
        return

    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as exc:
        raise RuntimeError("The MCP Python SDK is missing; install the project requirements.") from exc

    schemas = []
    active_tools = {}
    seen_names = state.catalog.known_tool_names
    for server_name, config in servers.items():
        try:
            params = StdioServerParameters(
                command=config["command"],
                args=config["args"],
                env=config["env"],
                cwd=config["cwd"],
            )
            read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await asyncio.wait_for(session.initialize(), timeout=20)
            listed = await asyncio.wait_for(session.list_tools(), timeout=20)
        except Exception as exc:
            _logger.warning("MCP server %s unavailable (%s)", server_name, type(exc).__name__)
            state.mcp_status.append({
                "server": server_name,
                "status": "unavailable",
                "reason": type(exc).__name__,
            })
            continue

        server_tool_count = 0
        for tool in listed.tools:
            schema = _tool_schema(server_name, tool)
            if schema is None:
                continue
            exposed_name = schema["function"]["name"]
            if exposed_name in seen_names:
                _logger.warning("Skipping duplicate MCP tool name from server %s", server_name)
                continue
            seen_names.add(exposed_name)
            schemas.append(schema)
            active_tools[exposed_name] = ActiveTool(session, server_name, tool.name)
            server_tool_count += 1
        state.mcp_status.append({
            "server": server_name,
            "status": "connected",
            "tools": server_tool_count,
        })

    state.external_tools.update(active_tools)
    state.catalog.add_dynamic_tools("mcp", schemas)


async def call_tool(active: ActiveTool, arguments: dict) -> str:
    result = await active.session.call_tool(active.tool_name, arguments)
    parts = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            kind = getattr(item, "type", "content")
            parts.append(f"[MCP {kind} content omitted]")
    structured = getattr(result, "structuredContent", None)
    if structured is not None and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False, default=str))
    output = "\n".join(parts) or "(MCP tool returned no content)"
    if getattr(result, "isError", False):
        return f"Error: MCP tool {active.server_name}/{active.tool_name} failed:\n{output}"
    return output
