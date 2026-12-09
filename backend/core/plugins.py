"""Claude Code-compatible plugins.

Asrār reads plugins in the same format as Claude Code, so a plugin from a Claude
Code marketplace installs and runs without changes:

    <plugin>/
      .claude-plugin/plugin.json   manifest (optional; only "name" is required)
      skills/<name>/SKILL.md       skills       → /<plugin>:<name>
      commands/**/*.md             commands     → /<plugin>:<path:with:colons>
      agents/**/*.md               subagents    → spawn_agent subagent_type "<plugin>:<name>"
      hooks/hooks.json             hooks        (PreToolUse, PostToolUse, Stop, …)
      .mcp.json                    MCP servers  (stdio, http, sse)

On-disk state mirrors ``~/.claude/plugins`` under ``~/.asrar/plugins``
(``ASRAR_HOME`` moves ``~/.asrar``):

    known_marketplaces.json                 marketplaces that were added
    marketplaces/<name>/                    their cloned copies
    cache/<marketplace>/<plugin>/<version>/ installed copies (${CLAUDE_PLUGIN_ROOT})
    data/<plugin>-<marketplace>/            persistent data   (${CLAUDE_PLUGIN_DATA})
    installed_plugins.json                  what is installed where
    config/<plugin>-<marketplace>.json      values for a plugin's userConfig

``~/.asrar/settings.json`` holds ``enabledPlugins`` (``{"name@marketplace": bool}``)
and optional user ``hooks``, in Claude Code's settings format.
``ASRAR_PLUGIN_DIRS`` (os.pathsep-separated) loads plugin folders in place as
``<name>@inline``, like ``claude --plugin-dir``.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("asrar.plugins")

PLUGIN_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
MARKETPLACE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
COMPONENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
GITHUB_SHORTHAND = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[@#]([^\s]+))?$")
INLINE_MARKETPLACE = "inline"
GIT_TIMEOUT = 300
MAX_MARKDOWN_BYTES = 512 * 1024

# Marketplaces a user can add with one click; nothing is fetched until they do.
SUGGESTED_MARKETPLACES = [
    {"name": "claude-plugins-official", "source": "anthropics/claude-plugins-official",
     "description": "Anthropic's official Claude Code plugin directory."},
    {"name": "knowledge-work-plugins", "source": "anthropics/knowledge-work-plugins",
     "description": "Anthropic's plugins for engineering, sales, finance, legal, design and other roles."},
]

# Parts of the plugin format Asrār does not run yet; reported per plugin.
UNSUPPORTED_COMPONENTS = {
    "lspServers": "LSP servers", "outputStyles": "output styles", "themes": "themes",
    "monitors": "monitors", "workflows": "workflows", "channels": "channels",
}


class PluginError(ValueError):
    """A plugin, marketplace or source cannot be used."""


# ─────────────────────────────────────────────────────────────
# Paths and small JSON stores
# ─────────────────────────────────────────────────────────────

def asrar_home() -> Path:
    return Path(os.environ.get("ASRAR_HOME") or Path.home() / ".asrar").expanduser()


def plugins_home() -> Path:
    return asrar_home() / "plugins"


def settings_path() -> Path:
    return asrar_home() / "settings.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: Path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("cannot read %s: %s", path, exc)
        return default
    return value if isinstance(value, type(default)) else default


def _write_json(path: Path, value, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        temporary = Path(handle.name)
    if private:
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    _invalidate()


def read_settings() -> dict:
    return _read_json(settings_path(), {})


def write_settings(settings: dict) -> None:
    _write_json(settings_path(), settings)


def _known_marketplaces() -> dict:
    return _read_json(plugins_home() / "known_marketplaces.json", {})


def _installed() -> dict:
    data = _read_json(plugins_home() / "installed_plugins.json", {})
    data.setdefault("version", 2)
    data.setdefault("plugins", {})
    return data


def plugin_id(name: str, marketplace: str) -> str:
    return f"{name}@{marketplace}"


def split_id(value: str) -> tuple[str, str | None]:
    name, _, marketplace = value.partition("@")
    return name, marketplace or None


def _safe_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", value.replace("@", "-"))


def data_dir(pid: str) -> Path:
    return plugins_home() / "data" / _safe_id(pid)


# ─────────────────────────────────────────────────────────────
# Markdown with front matter (SKILL.md, commands, agents)
# ─────────────────────────────────────────────────────────────

def _simple_frontmatter(block: str) -> dict:
    """Line-by-line fallback for front matter that is not strict YAML
    (unquoted colons in descriptions are common in published plugins)."""
    values: dict[str, Any] = {}
    key = None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1] in (" ", "\t") and key:
            stripped = line.strip()
            if stripped.startswith("- "):
                current = values.get(key)
                values[key] = (current if isinstance(current, list) else []) + [stripped[2:].strip().strip("'\"")]
            else:
                values[key] = f"{values.get(key) or ''} {stripped}".strip()
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        values[key] = "" if value in ("|", ">", "|-", ">-") else value.strip("'\"")
    return values


def parse_markdown(text: str) -> tuple[dict, str]:
    """Split ``---`` front matter from the body. Unknown or broken front matter
    yields ``{}`` rather than an error, as Claude Code tolerates it."""
    if text.startswith("﻿"):
        text = text[1:]
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            block = "\n".join(lines[1:index])
            body = "\n".join(lines[index + 1:])
            break
    else:
        return {}, text
    try:
        import yaml
        meta = yaml.safe_load(block) if block.strip() else {}
        if not isinstance(meta, dict):
            meta = _simple_frontmatter(block)
    except Exception:
        meta = _simple_frontmatter(block)
    return {str(k): v for k, v in meta.items()}, body.lstrip("\n")


def _read_markdown(path: Path) -> tuple[dict, str] | None:
    try:
        if path.stat().st_size > MAX_MARKDOWN_BYTES:
            return None
        return parse_markdown(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def _as_list(value) -> list[str]:
    """Tool lists may be a YAML list or a comma/space separated string."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [item.strip() for item in re.split(r",(?![^()]*\))", value) if item.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value)]


def _truthy(value) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "yes", "1"})


def _first_paragraph(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped[:300]
    return ""


# ─────────────────────────────────────────────────────────────
# The loaded plugin
# ─────────────────────────────────────────────────────────────

@dataclass
class Plugin:
    id: str
    name: str
    marketplace: str
    root: Path
    manifest: dict
    enabled: bool
    version: str = ""
    scope: str = "user"
    skills: list[dict] = field(default_factory=list)     # skills and commands
    agents: list[dict] = field(default_factory=list)
    hooks: dict[str, list] = field(default_factory=dict)  # event → matcher groups
    mcp_servers: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)

    @property
    def data_dir(self) -> Path:
        return data_dir(self.id)

    @property
    def description(self) -> str:
        return str(self.manifest.get("description") or "")

    @property
    def display_name(self) -> str:
        return str(self.manifest.get("displayName") or self.name)

    def summary(self) -> dict:
        author = self.manifest.get("author")
        commands = sorted({
            hook.get("command") or " ".join([str(hook.get("command", ""))] + [str(a) for a in hook.get("args", [])])
            for groups in self.hooks.values() for group in groups for hook in group.get("hooks", [])
            if isinstance(hook, dict) and hook.get("type", "command") == "command"
        })
        return {
            "id": self.id, "name": self.name, "marketplace": self.marketplace,
            "display_name": self.display_name, "description": self.description,
            "version": self.version, "enabled": self.enabled, "scope": self.scope,
            "author": author.get("name") if isinstance(author, dict) else author,
            "homepage": self.manifest.get("homepage"), "path": str(self.root),
            "skills": [{"name": s["name"], "description": s["description"], "kind": s["kind"]} for s in self.skills],
            "agents": [{"name": a["name"], "description": a["description"]} for a in self.agents],
            "hooks": {event: sum(len(g.get("hooks", [])) for g in groups) for event, groups in self.hooks.items()},
            "hook_commands": commands,
            "mcp_servers": [
                {"name": name, "type": _mcp_type(cfg), "url": cfg.get("url") or None,
                 "command": cfg.get("command") or None}
                for name, cfg in self.mcp_servers.items()
            ],
            "user_config": self.manifest.get("userConfig") if isinstance(self.manifest.get("userConfig"), dict) else {},
            "runs_code": self.runs_code,
            "errors": self.errors, "warnings": self.warnings, "unsupported": self.unsupported,
        }

    @property
    def runs_code(self) -> bool:
        """Hooks and stdio MCP servers start programs from the plugin."""
        return bool(self.hooks) or any(_mcp_type(cfg) == "stdio" for cfg in self.mcp_servers.values())


def _mcp_type(config: dict) -> str:
    kind = str(config.get("type") or config.get("transport") or "").lower()
    if kind in {"http", "streamable_http", "streamable-http"}:
        return "http"
    if kind == "sse":
        return "sse"
    if kind == "stdio" or config.get("command"):
        return "stdio"
    return "http" if config.get("url") is not None else "stdio"


# ─────────────────────────────────────────────────────────────
# Variable substitution
# ─────────────────────────────────────────────────────────────

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.]*)(?::-([^}]*))?\}")


def user_config_values(plugin: Plugin) -> dict:
    schema = plugin.manifest.get("userConfig") if isinstance(plugin.manifest.get("userConfig"), dict) else {}
    stored = _read_json(plugins_home() / "config" / f"{_safe_id(plugin.id)}.json", {})
    values = {}
    for key, spec in schema.items():
        if key in stored:
            values[key] = stored[key]
        elif isinstance(spec, dict) and "default" in spec:
            values[key] = spec["default"]
    return values


def set_user_config(pid: str, values: dict) -> dict:
    plugin = get_plugin(pid)
    if plugin is None:
        raise PluginError(f"Plugin {pid} is not installed.")
    schema = plugin.manifest.get("userConfig") if isinstance(plugin.manifest.get("userConfig"), dict) else {}
    unknown = set(values) - set(schema)
    if unknown:
        raise PluginError(f"Unknown settings: {', '.join(sorted(unknown))}")
    path = plugins_home() / "config" / f"{_safe_id(pid)}.json"
    stored = _read_json(path, {})
    for key, value in values.items():
        if value is None:
            stored.pop(key, None)
        else:
            stored[key] = value
    _write_json(path, stored, private=True)
    return user_config_values(get_plugin(pid) or plugin)


def _env_store_path(pid: str) -> Path:
    return plugins_home() / "config" / f"{_safe_id(pid)}.env.json"


def stored_env(plugin: "Plugin") -> dict[str, str]:
    """Environment variables the user saved for one plugin (kept private, 0600)."""
    values = _read_json(_env_store_path(plugin.id), {})
    return {str(k): str(v) for k, v in values.items() if isinstance(v, (str, int, float))}


def set_plugin_env(pid: str, values: dict) -> list[str]:
    """Save (or with an empty value, remove) environment variables for a plugin.
    Returns the names that are set; values are never returned."""
    plugin = get_plugin(pid)
    if plugin is None:
        raise PluginError(f"Plugin {pid} is not installed.")
    stored = _read_json(_env_store_path(plugin.id), {})
    for name, value in values.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name)):
            raise PluginError(f"{name!r} is not a valid environment variable name.")
        if value is None or str(value) == "":
            stored.pop(name, None)
        else:
            stored[name] = str(value)
    _write_json(_env_store_path(plugin.id), stored, private=True)
    return sorted(stored)


def plugin_variables(plugin: "Plugin") -> list[dict]:
    """Environment variables a plugin's MCP servers and hooks refer to."""
    names: set[str] = set()

    def walk(value):
        if isinstance(value, str):
            names.update(m.group(1) for m in _VAR.finditer(value))
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(plugin.mcp_servers)
    walk(plugin.hooks)
    saved = stored_env(plugin)
    return [{"name": name, "saved": name in saved, "in_environment": bool(os.environ.get(name))}
            for name in sorted(names)
            if not name.startswith(("CLAUDE_", "user_config.")) and name not in {"HOME", "PATH", "USER", "PWD"}]


def _option_env_name(key: str) -> str:
    return "CLAUDE_PLUGIN_OPTION_" + re.sub(r"[^A-Za-z0-9]", "_", key).upper()


def plugin_env(plugin: Plugin, project_dir: str | None = None) -> dict[str, str]:
    """Variables Claude Code exports to a plugin's hooks and MCP servers."""
    env = {
        "CLAUDE_PLUGIN_ROOT": str(plugin.root),
        "CLAUDE_PLUGIN_DATA": str(plugin.data_dir),
        "CLAUDE_PROJECT_DIR": project_dir or _project_dir(),
    }
    for key, value in user_config_values(plugin).items():
        env[_option_env_name(key)] = value if isinstance(value, str) else json.dumps(value)
    env.update(stored_env(plugin))
    return env


def _project_dir() -> str:
    try:
        from core import workspace
        return str(workspace.current())
    except Exception:
        return os.getcwd()


def substitute(text: str, plugin: Plugin, *, project_dir: str | None = None,
               environment: bool = False, extra: dict | None = None) -> str:
    """Replace ${CLAUDE_PLUGIN_ROOT}, ${CLAUDE_PLUGIN_DATA}, ${CLAUDE_PROJECT_DIR},
    ${user_config.KEY} and, with ``environment``, ${VAR} / ${VAR:-default}."""
    if not isinstance(text, str) or "${" not in text:
        return text
    known = plugin_env(plugin, project_dir)
    config = user_config_values(plugin)
    saved = stored_env(plugin)
    extra = extra or {}

    def replace(match):
        name, default = match.group(1), match.group(2)
        if name in extra:
            return str(extra[name])
        if name in known and not name.startswith("CLAUDE_PLUGIN_OPTION_"):
            return known[name]
        if name.startswith("user_config."):
            value = config.get(name.split(".", 1)[1])
            return "" if value is None else (value if isinstance(value, str) else json.dumps(value))
        if environment:
            value = saved.get(name) or os.environ.get(name)
            if value is not None and value != "":
                return value
            if default is not None:
                return default
            return match.group(0)
        return match.group(0)

    return _VAR.sub(replace, text)


def unresolved_variables(text: str) -> list[str]:
    return [match.group(1) for match in _VAR.finditer(text or "")]


# ─────────────────────────────────────────────────────────────
# Reading one plugin's components
# ─────────────────────────────────────────────────────────────

def read_manifest(root: Path) -> tuple[dict, list[str]]:
    errors = []
    path = root / ".claude-plugin" / "plugin.json"
    if not path.is_file():
        return {}, errors
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"plugin.json is not valid JSON: {exc}"]
    if not isinstance(manifest, dict):
        return {}, ["plugin.json must be an object"]
    return manifest, errors


def _component_paths(root: Path, value, *, errors: list[str]) -> list[Path]:
    """Manifest component paths: a string or list of strings, relative to the root."""
    paths = []
    for item in ([value] if isinstance(value, str) else value if isinstance(value, list) else []):
        if not isinstance(item, str):
            continue
        if ".." in Path(item).parts:
            errors.append(f"path {item!r} leaves the plugin folder")
            continue
        candidate = (root / item).resolve()
        if not candidate.is_relative_to(root.resolve()):
            errors.append(f"path {item!r} leaves the plugin folder")
            continue
        if not candidate.exists():
            errors.append(f"path {item!r} does not exist")
            continue
        paths.append(candidate)
    return paths


def _skill_record(plugin_name: str, skill_dir: Path, path: Path, *, kind: str, short: str,
                  meta: dict, body: str) -> dict:
    description = str(meta.get("description") or "").strip() or _first_paragraph(body)
    when = str(meta.get("when_to_use") or meta.get("when-to-use") or "").strip()
    if when:
        description = f"{description} {when}".strip()
    return {
        "name": f"{plugin_name}:{short}",
        "short": short,
        "plugin": plugin_name,
        "kind": kind,
        "description": " ".join(description.split()),
        "argument_hint": str(meta.get("argument-hint") or meta.get("argumentHint") or ""),
        "allowed_tools": _as_list(meta.get("allowed-tools") or meta.get("allowedTools")),
        "model": str(meta.get("model") or ""),
        "model_invocable": not _truthy(meta.get("disable-model-invocation")),
        "user_invocable": meta.get("user-invocable", True) is not False and str(meta.get("user-invocable")).lower() != "false",
        "path": str(path),
        "base_dir": str(skill_dir),
        "body": body,
    }


def _load_skills(root: Path, manifest: dict, plugin_name: str, errors: list[str]) -> list[dict]:
    roots = []
    if (root / "skills").is_dir():
        roots.append((root / "skills").resolve())
    roots += _component_paths(root, manifest.get("skills"), errors=errors)
    skills, seen = [], set()
    for base in dict.fromkeys(roots):
        files = [base / "SKILL.md"] if (base / "SKILL.md").is_file() else sorted(base.glob("*/SKILL.md"))
        for path in files:
            parsed = _read_markdown(path)
            if parsed is None:
                continue
            meta, body = parsed
            short = str(meta.get("name") or path.parent.name).strip()
            if not COMPONENT_NAME.fullmatch(short) or short in seen:
                continue
            seen.add(short)
            skills.append(_skill_record(plugin_name, path.parent, path, kind="skill", short=short, meta=meta, body=body))
    return skills


def _load_commands(root: Path, manifest: dict, plugin_name: str, errors: list[str],
                   taken: set[str]) -> list[dict]:
    spec = manifest.get("commands")
    commands = []
    if isinstance(spec, dict):  # object map: {name: {source | content, description, …}}
        for short, item in spec.items():
            if not COMPONENT_NAME.fullmatch(str(short)) or not isinstance(item, dict) or short in taken:
                continue
            if "content" in item:
                meta, body = parse_markdown(str(item["content"]))
                path = root / ".claude-plugin" / "plugin.json"
            else:
                found = _component_paths(root, item.get("source"), errors=errors)
                parsed = _read_markdown(found[0]) if found else None
                if parsed is None:
                    continue
                meta, body = parsed
                path = found[0]
            meta = {**meta, **{k: v for k, v in {
                "description": item.get("description"), "argument-hint": item.get("argumentHint"),
                "model": item.get("model"), "allowed-tools": item.get("allowedTools"),
            }.items() if v}}
            taken.add(short)
            commands.append(_skill_record(plugin_name, path.parent, path, kind="command", short=short, meta=meta, body=body))
        return commands

    bases = _component_paths(root, spec, errors=errors) if spec else (
        [(root / "commands").resolve()] if (root / "commands").is_dir() else []
    )
    for base in bases:
        files = [base] if base.is_file() else sorted(base.rglob("*.md"))
        for path in files:
            relative = path.relative_to(base) if base.is_dir() else Path(path.name)
            short = ":".join(relative.with_suffix("").parts)
            if not all(COMPONENT_NAME.fullmatch(part) for part in short.split(":")) or short in taken:
                continue
            parsed = _read_markdown(path)
            if parsed is None:
                continue
            meta, body = parsed
            taken.add(short)
            commands.append(_skill_record(plugin_name, path.parent, path, kind="command", short=short, meta=meta, body=body))
    return commands


def _load_agents(root: Path, manifest: dict, plugin_name: str, errors: list[str]) -> list[dict]:
    spec = manifest.get("agents")
    bases = _component_paths(root, spec, errors=errors) if spec else (
        [(root / "agents").resolve()] if (root / "agents").is_dir() else []
    )
    agents, seen = [], set()
    for base in bases:
        files = [base] if base.is_file() else sorted(base.rglob("*.md"))
        for path in files:
            parsed = _read_markdown(path)
            if parsed is None:
                continue
            meta, body = parsed
            relative = path.relative_to(base).with_suffix("") if base.is_dir() else Path(path.stem)
            default = ":".join(relative.parts)
            short = str(meta.get("name") or default).strip()
            if relative.parent.parts and meta.get("name"):
                short = ":".join(relative.parent.parts + (short,))
            if not all(COMPONENT_NAME.fullmatch(part) for part in short.split(":")) or short in seen:
                continue
            seen.add(short)
            agents.append({
                "name": f"{plugin_name}:{short}",
                "short": short,
                "plugin": plugin_name,
                "description": " ".join(str(meta.get("description") or _first_paragraph(body)).split()),
                "tools": _as_list(meta.get("tools")),
                "disallowed_tools": _as_list(meta.get("disallowedTools") or meta.get("disallowed-tools")),
                "model": str(meta.get("model") or "inherit"),
                "max_turns": meta.get("maxTurns") if isinstance(meta.get("maxTurns"), int) else None,
                "skills": _as_list(meta.get("skills")),
                "prompt": body.strip(),
                "path": str(path),
            })
    return agents


def _hook_documents(root: Path, manifest: dict, errors: list[str]) -> list[dict]:
    documents = []
    default = root / "hooks" / "hooks.json"
    sources: list = [default] if default.is_file() else []
    spec = manifest.get("hooks")
    for item in ([spec] if isinstance(spec, (str, dict)) else spec if isinstance(spec, list) else []):
        if isinstance(item, dict):
            sources.append(item)
        elif isinstance(item, str):
            sources += [p for p in _component_paths(root, item, errors=errors) if p != default.resolve()]
    for source in sources:
        if isinstance(source, dict):
            documents.append(source)
            continue
        try:
            document = json.loads(Path(source).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{Path(source).name} is not valid JSON: {exc}")
            continue
        if isinstance(document, dict):
            documents.append(document)
    return documents


def merge_hook_documents(documents: list[dict], errors: list[str] | None = None) -> dict[str, list]:
    """Combine hook documents ({"hooks": {Event: [groups]}} or {Event: [groups]})."""
    merged: dict[str, list] = {}
    for document in documents:
        events = document.get("hooks") if isinstance(document.get("hooks"), dict) else document
        for event, groups in events.items():
            if event in {"description", "$schema"}:
                continue
            if not isinstance(groups, list):
                if errors is not None:
                    errors.append(f"hooks for {event} must be a list")
                continue
            valid = [g for g in groups if isinstance(g, dict) and isinstance(g.get("hooks"), list)]
            merged.setdefault(event, []).extend(valid)
    return merged


def _load_mcp(root: Path, manifest: dict, errors: list[str]) -> dict[str, dict]:
    servers: dict[str, dict] = {}
    sources: list = []
    if (root / ".mcp.json").is_file():
        sources.append(root / ".mcp.json")
    spec = manifest.get("mcpServers")
    for item in ([spec] if isinstance(spec, (str, dict)) else spec if isinstance(spec, list) else []):
        if isinstance(item, dict):
            sources.append(item)
        elif isinstance(item, str):
            sources += _component_paths(root, item, errors=errors)
    for source in sources:
        if isinstance(source, dict):
            document = source
        else:
            try:
                document = json.loads(Path(source).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{Path(source).name} is not valid JSON: {exc}")
                continue
        if not isinstance(document, dict):
            continue
        entries = document.get("mcpServers") if isinstance(document.get("mcpServers"), dict) else document
        for name, config in entries.items():
            if isinstance(name, str) and isinstance(config, dict):
                servers[name] = config
    return servers


def load_plugin(root: Path, *, marketplace: str, enabled: bool = True, entry: dict | None = None,
                version: str = "", scope: str = "user") -> Plugin:
    root = Path(root).resolve()
    manifest, errors = read_manifest(root)
    warnings: list[str] = []
    entry = {k: v for k, v in (entry or {}).items() if k not in {"source", "sha", "ref"}}
    if entry:
        strict = entry.get("strict", True) is not False
        combined = dict(entry)
        combined.update(manifest)
        for key in ("commands", "agents", "skills", "hooks", "mcpServers"):
            if key in entry and key in manifest and strict:
                combined[key] = _as_component_list(manifest[key]) + _as_component_list(entry[key])
            elif key in entry and key in manifest and not strict:
                errors.append(f"marketplace entry and plugin.json both declare {key} with strict: false")
        manifest = combined
    name = str(manifest.get("name") or root.name)
    if not PLUGIN_NAME.fullmatch(name):
        errors.append(f"invalid plugin name {name!r}")
    manifest.setdefault("name", name)
    plugin = Plugin(
        id=plugin_id(name, marketplace), name=name, marketplace=marketplace, root=root,
        manifest=manifest, enabled=enabled, scope=scope,
        version=str(manifest.get("version") or version or ""), errors=errors, warnings=warnings,
    )
    try:
        plugin.skills = _load_skills(root, manifest, name, errors)
        taken = {skill["short"] for skill in plugin.skills}
        plugin.skills += _load_commands(root, manifest, name, errors, taken)
        plugin.agents = _load_agents(root, manifest, name, errors)
        plugin.hooks = merge_hook_documents(_hook_documents(root, manifest, errors), errors)
        plugin.mcp_servers = _load_mcp(root, manifest, errors)
    except Exception as exc:  # a broken plugin must not break the others
        logger.exception("plugin %s failed to load", name)
        errors.append(f"failed to load: {exc}")
    for key, label in UNSUPPORTED_COMPONENTS.items():
        if manifest.get(key):
            plugin.unsupported.append(label)
    for folder, label in (("output-styles", "output styles"), ("themes", "themes"), ("bin", "bin/ executables")):
        if (root / folder).is_dir() and label not in plugin.unsupported:
            plugin.unsupported.append(label)
    if (root / ".lsp.json").is_file() and "LSP servers" not in plugin.unsupported:
        plugin.unsupported.append("LSP servers")
    for groups in plugin.hooks.values():
        for group in groups:
            for hook in group.get("hooks", []):
                kind = hook.get("type", "command") if isinstance(hook, dict) else None
                if kind not in {"command", "http"}:
                    label = f"{kind} hooks"
                    if label not in plugin.unsupported:
                        plugin.unsupported.append(label)
    return plugin


def _as_component_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def validate(path: str | Path) -> dict:
    """``claude plugin validate`` for one plugin folder or marketplace."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        return {"ok": False, "errors": [f"{root} is not a folder"], "warnings": []}
    if (root / ".claude-plugin" / "marketplace.json").is_file() and not (root / ".claude-plugin" / "plugin.json").is_file():
        try:
            market = read_marketplace(root)
        except PluginError as exc:
            return {"ok": False, "kind": "marketplace", "errors": [str(exc)], "warnings": []}
        return {"ok": True, "kind": "marketplace", "name": market["name"],
                "plugins": len(market["plugins"]), "errors": [], "warnings": []}
    plugin = load_plugin(root, marketplace=INLINE_MARKETPLACE)
    warnings = list(plugin.warnings)
    if not (root / ".claude-plugin" / "plugin.json").is_file():
        warnings.append("no .claude-plugin/plugin.json; the folder name is used as the plugin name")
    if not (plugin.skills or plugin.agents or plugin.hooks or plugin.mcp_servers):
        warnings.append("the plugin has no skills, commands, agents, hooks or MCP servers")
    for label in plugin.unsupported:
        warnings.append(f"Asrār does not run {label} yet")
    return {"ok": not plugin.errors, "kind": "plugin", "name": plugin.name, "errors": plugin.errors,
            "warnings": warnings, "summary": plugin.summary()}


# ─────────────────────────────────────────────────────────────
# Loading everything (cached)
# ─────────────────────────────────────────────────────────────

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"key": None, "plugins": [], "at": 0.0}


def _invalidate() -> None:
    with _cache_lock:
        _cache["key"] = None


def _signature() -> tuple:
    parts = [os.environ.get("ASRAR_PLUGIN_DIRS", ""), str(asrar_home())]
    for path in (settings_path(), plugins_home() / "installed_plugins.json", plugins_home() / "known_marketplaces.json"):
        try:
            stat = path.stat()
            parts.append(f"{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            parts.append("-")
    return tuple(parts)


def reload() -> list[Plugin]:
    _invalidate()
    return load_all()


def load_all() -> list[Plugin]:
    """Every installed plugin (enabled or not), plus inline plugin folders."""
    key = _signature()
    with _cache_lock:
        # Inline folders may be edited in place; re-read them every few seconds.
        if _cache["key"] == key and (not key[0] or time.monotonic() - _cache["at"] < 3):
            return list(_cache["plugins"])
    settings = read_settings()
    enabled_map = settings.get("enabledPlugins") if isinstance(settings.get("enabledPlugins"), dict) else {}
    plugins: list[Plugin] = []
    for pid, records in sorted(_installed()["plugins"].items()):
        record = records[0] if isinstance(records, list) and records else records if isinstance(records, dict) else None
        if not record:
            continue
        name, marketplace = split_id(pid)
        install_path = Path(record.get("installPath", ""))
        if not install_path.is_dir():
            broken = Plugin(id=pid, name=name, marketplace=marketplace or "", root=install_path,
                            manifest={"name": name}, enabled=False, errors=["installed files are missing; reinstall it"])
            plugins.append(broken)
            continue
        default_on = record.get("defaultEnabled", True) is not False
        enabled = enabled_map.get(pid, default_on) is True
        plugin = load_plugin(install_path, marketplace=marketplace or "", enabled=enabled,
                             entry=record.get("entry"), version=record.get("version", ""),
                             scope=record.get("scope", "user"))
        plugin.id = pid
        plugins.append(plugin)
    for folder in filter(None, os.environ.get("ASRAR_PLUGIN_DIRS", "").split(os.pathsep)):
        root = Path(folder).expanduser()
        if root.is_dir():
            plugin = load_plugin(root, marketplace=INLINE_MARKETPLACE, scope="inline")
            plugin.enabled = enabled_map.get(plugin.id, True) is True
            plugins.append(plugin)
    with _cache_lock:
        _cache.update(key=key, plugins=plugins, at=time.monotonic())
    return list(plugins)


def enabled_plugins() -> list[Plugin]:
    return [plugin for plugin in load_all() if plugin.enabled and not _fatal(plugin)]


def _fatal(plugin: Plugin) -> bool:
    return any("invalid plugin name" in error or "missing" in error or "failed to load" in error
               for error in plugin.errors)


def get_plugin(pid: str) -> Plugin | None:
    name, marketplace = split_id(pid)
    matches = [p for p in load_all() if p.id == pid or (marketplace is None and p.name == name)]
    return matches[0] if len(matches) == 1 else None


# Lookups used by the agent engine.

def skill_entries() -> list[dict]:
    return [skill for plugin in enabled_plugins() for skill in plugin.skills]


def agent_definitions() -> dict[str, dict]:
    return {agent["name"]: agent for plugin in enabled_plugins() for agent in plugin.agents}


def plugin_for(name: str) -> Plugin | None:
    for plugin in enabled_plugins():
        if plugin.name == name:
            return plugin
    return None


def set_enabled(pid: str, enabled: bool) -> Plugin:
    plugin = get_plugin(pid)
    if plugin is None:
        raise PluginError(f"Plugin {pid} is not installed.")
    if enabled and _fatal(plugin):
        raise PluginError(f"Plugin {plugin.id} cannot be enabled: {'; '.join(plugin.errors)}")
    settings = read_settings()
    enabled_map = settings.setdefault("enabledPlugins", {})
    enabled_map[plugin.id] = bool(enabled)
    write_settings(settings)
    return get_plugin(plugin.id) or plugin


# ─────────────────────────────────────────────────────────────
# Fetching: git, archives, npm
# ─────────────────────────────────────────────────────────────

def _git(*args: str, cwd: Path | None = None, timeout: int = GIT_TIMEOUT) -> str:
    if shutil.which("git") is None:
        raise PluginError("git is not installed; install git to add marketplaces and plugins from repositories.")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo"}
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise PluginError(f"git {args[0]} timed out") from exc
    if done.returncode != 0:
        message = (done.stderr or done.stdout).strip().splitlines()
        raise PluginError(f"git {args[0]} failed: {message[-1] if message else done.returncode}")
    return done.stdout.strip()


def _validate_remote(url: str) -> str:
    if not re.match(r"^(https://|git@[A-Za-z0-9.-]+:|ssh://|file://)", url):
        raise PluginError(f"Unsupported repository URL: {url}")
    return url


def _git_fetch(url: str, destination: Path, *, ref: str | None = None, sha: str | None = None,
               subdir: str | None = None) -> str:
    """Shallow-fetch a repository (optionally one sub-folder) into ``destination``.
    Returns the commit SHA."""
    _validate_remote(url)
    destination.mkdir(parents=True)
    _git("init", "-q", cwd=destination)
    _git("remote", "add", "origin", url, cwd=destination)
    if subdir:
        _git("config", "core.sparseCheckout", "true", cwd=destination)
        _git("sparse-checkout", "set", "--no-cone", f"/{subdir.strip('/')}/", cwd=destination)
    filters = ["--filter=blob:none"] if subdir else []
    fetched = False
    if sha:
        try:
            _git("fetch", "-q", "--depth", "1", *filters, "origin", sha, cwd=destination)
            fetched = True
        except PluginError:
            logger.info("pinned commit %s not fetchable; using %s", sha, ref or "the default branch")
    if not fetched:
        _git("fetch", "-q", "--depth", "1", *filters, "origin", ref or "HEAD", cwd=destination)
    _git("checkout", "-q", "FETCH_HEAD", cwd=destination)
    return _git("rev-parse", "HEAD", cwd=destination)


def _safe_extract(archive: bytes, destination: Path, name: str) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    if name.endswith(".zip") or archive[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for member in bundle.infolist():
                target = (destination / member.filename).resolve()
                if not target.is_relative_to(root):
                    raise PluginError("archive contains a path outside its folder")
            bundle.extractall(destination)
        return
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as bundle:
        for member in bundle.getmembers():
            target = (destination / member.name).resolve()
            if not target.is_relative_to(root) or member.issym() or member.islnk() or member.isdev():
                raise PluginError("archive contains an unsafe entry")
        bundle.extractall(destination)


def _single_child(folder: Path) -> Path:
    children = [child for child in folder.iterdir() if child.name not in {".DS_Store", "__MACOSX"}]
    return children[0] if len(children) == 1 and children[0].is_dir() else folder


def _download(url: str, limit: int = 100 * 1024 * 1024) -> bytes:
    if not url.startswith("https://"):
        raise PluginError("Archives must be downloaded over https.")
    import httpx
    with httpx.stream("GET", url, follow_redirects=True, timeout=60) as response:
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > limit:
                raise PluginError("download is larger than 100 MB")
            chunks.append(chunk)
    return b"".join(chunks)


def _fetch_source(source, *, marketplace_root: Path | None, metadata: dict, workdir: Path) -> tuple[Path, str]:
    """Materialise a plugin source in ``workdir``. Returns (plugin folder, version hint)."""
    if isinstance(source, str):
        if marketplace_root is None:
            raise PluginError("relative plugin sources need a marketplace with local files")
        relative = source
        plugin_root = metadata.get("pluginRoot") if isinstance(metadata, dict) else None
        if plugin_root and not source.startswith(("./", "../", "/")):
            relative = str(Path(plugin_root) / source)
        folder = (marketplace_root / relative).resolve()
        if not folder.is_relative_to(marketplace_root.resolve()) or not folder.is_dir():
            raise PluginError(f"plugin source {source!r} is not a folder in the marketplace")
        return folder, ""
    if not isinstance(source, dict):
        raise PluginError("plugin source must be a path or an object")
    kind = source.get("source")
    if kind == "github":
        repo = str(source.get("repo") or "")
        if not GITHUB_SHORTHAND.fullmatch(repo):
            raise PluginError(f"invalid GitHub repository {repo!r}")
        sha = _git_fetch(f"https://github.com/{repo}.git", workdir / "repo", ref=source.get("ref"), sha=source.get("sha"))
        return workdir / "repo", sha
    if kind in {"url", "git"}:
        sha = _git_fetch(str(source.get("url") or ""), workdir / "repo", ref=source.get("ref"), sha=source.get("sha"))
        return workdir / "repo", sha
    if kind == "git-subdir":
        subdir = str(source.get("path") or "").strip("/")
        if not subdir or ".." in Path(subdir).parts:
            raise PluginError("git-subdir needs a path inside the repository")
        sha = _git_fetch(str(source.get("url") or ""), workdir / "repo", ref=source.get("ref"),
                         sha=source.get("sha"), subdir=subdir)
        folder = (workdir / "repo" / subdir).resolve()
        if not folder.is_dir():
            raise PluginError(f"{subdir} was not found in the repository")
        return folder, sha
    if kind == "archive":
        url = str(source.get("url") or "")
        data = _download(url)
        expected = str(source.get("sha256") or "").lower()
        digest = hashlib.sha256(data).hexdigest()
        if expected and digest != expected:
            raise PluginError("archive checksum does not match sha256")
        _safe_extract(data, workdir / "archive", url.split("?")[0])
        return _single_child(workdir / "archive"), digest[:12]
    if kind == "npm":
        if shutil.which("npm") is None:
            raise PluginError("npm is not installed; it is needed for npm plugin sources.")
        package = str(source.get("package") or "")
        if not re.fullmatch(r"(@[a-z0-9._-]+/)?[a-z0-9._-]+", package):
            raise PluginError(f"invalid npm package {package!r}")
        spec = f"{package}@{source['version']}" if source.get("version") else package
        args = ["npm", "pack", spec, "--silent", "--pack-destination", str(workdir)]
        if source.get("registry"):
            args += ["--registry", str(source["registry"])]
        done = subprocess.run(args, capture_output=True, text=True, timeout=GIT_TIMEOUT, cwd=workdir)
        if done.returncode != 0:
            raise PluginError(f"npm pack failed: {(done.stderr or '').strip()[-200:]}")
        tarballs = sorted(workdir.glob("*.tgz"))
        if not tarballs:
            raise PluginError("npm pack produced no package")
        _safe_extract(tarballs[0].read_bytes(), workdir / "npm", tarballs[0].name)
        return _single_child(workdir / "npm"), ""
    if kind == "command":
        raise PluginError("Plugins built by a marketplace command are not supported; Asrār does not run "
                          "marketplace build commands.")
    if kind in {"directory", "path"}:
        folder = Path(str(source.get("path") or "")).expanduser().resolve()
        if not folder.is_dir():
            raise PluginError(f"{folder} is not a folder")
        return folder, ""
    raise PluginError(f"unsupported plugin source type {kind!r}")


def _content_hash(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if ".git" in path.parts or not path.is_file():
            continue
        digest.update(str(path.relative_to(folder)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _install_dependencies(folder: Path) -> list[str]:
    """Claude Code installs locked npm/bun dependencies with lifecycle scripts off."""
    if not (folder / "package.json").is_file():
        return []
    if (folder / "bun.lock").is_file() or (folder / "bun.lockb").is_file():
        command = ["bun", "install", "--frozen-lockfile", "--ignore-scripts", "--production"]
    elif (folder / "package-lock.json").is_file() or (folder / "npm-shrinkwrap.json").is_file():
        command = ["npm", "ci", "--ignore-scripts", "--omit=dev", "--no-audit", "--no-fund"]
    else:
        return []
    if shutil.which(command[0]) is None:
        return [f"{command[0]} is not installed, so the plugin's dependencies were not installed"]
    try:
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return ["installing the plugin's dependencies timed out"]
    if done.returncode != 0:
        return [f"installing dependencies failed: {(done.stderr or '').strip()[-200:]}"]
    return []


# ─────────────────────────────────────────────────────────────
# Marketplaces
# ─────────────────────────────────────────────────────────────

def read_marketplace(root: Path) -> dict:
    path = root / ".claude-plugin" / "marketplace.json"
    if not path.is_file():
        path = root / "marketplace.json" if (root / "marketplace.json").is_file() else path
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PluginError("No .claude-plugin/marketplace.json was found.") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise PluginError(f"marketplace.json is not valid JSON: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("plugins"), list):
        raise PluginError("marketplace.json needs a plugins list")
    name = str(document.get("name") or "")
    if not MARKETPLACE_NAME.fullmatch(name):
        raise PluginError(f"invalid marketplace name {name!r}")
    plugins = []
    for entry in document["plugins"]:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and "source" in entry:
            plugins.append(entry)
    return {**document, "name": name, "plugins": plugins}


def parse_marketplace_source(value: str) -> dict:
    """Accepts what ``claude plugin marketplace add`` accepts."""
    value = value.strip()
    if not value:
        raise PluginError("Enter a GitHub owner/repo, a git URL, a marketplace.json URL or a local folder.")
    expanded = Path(value).expanduser()
    if value.startswith(("/", "~", "./", "../")) or expanded.exists():
        if expanded.is_file() and expanded.name.endswith(".json"):
            return {"source": "file", "path": str(expanded.resolve())}
        if not expanded.is_dir():
            raise PluginError(f"{expanded} does not exist")
        return {"source": "directory", "path": str(expanded.resolve())}
    if value.startswith("https://") and value.split("?")[0].endswith(".json"):
        return {"source": "url", "url": value}
    match = re.fullmatch(r"https://github\.com/([^/\s]+/[^/\s#@]+?)(?:\.git)?/?(?:[#@](\S+))?", value)
    if match:
        source = {"source": "github", "repo": match.group(1)}
        if match.group(2):
            source["ref"] = match.group(2)
        return source
    if value.startswith(("https://", "git@", "ssh://")):
        url, _, ref = value.partition("#")
        source = {"source": "git", "url": url}
        if ref:
            source["ref"] = ref
        return source
    match = GITHUB_SHORTHAND.fullmatch(value)
    if match:
        source = {"source": "github", "repo": f"{match.group(1)}/{match.group(2)}"}
        if match.group(3):
            source["ref"] = match.group(3)
        return source
    raise PluginError(f"Unrecognized marketplace source: {value}")


def _materialise_marketplace(source: dict, workdir: Path) -> Path:
    kind = source["source"]
    if kind == "directory":
        return Path(source["path"])
    if kind == "file":
        folder = workdir / "market" / ".claude-plugin"
        folder.mkdir(parents=True)
        shutil.copyfile(source["path"], folder / "marketplace.json")
        return workdir / "market"
    if kind == "url":
        data = _download(source["url"], limit=10 * 1024 * 1024)
        folder = workdir / "market" / ".claude-plugin"
        folder.mkdir(parents=True)
        (folder / "marketplace.json").write_bytes(data)
        return workdir / "market"
    if kind == "github":
        _git_fetch(f"https://github.com/{source['repo']}.git", workdir / "market", ref=source.get("ref"))
        return workdir / "market"
    if kind == "git":
        _git_fetch(source["url"], workdir / "market", ref=source.get("ref"))
        return workdir / "market"
    raise PluginError(f"unsupported marketplace source {kind!r}")


def add_marketplace(value: str | dict) -> dict:
    source = parse_marketplace_source(value) if isinstance(value, str) else dict(value)
    home = plugins_home()
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home) as temporary:
        folder = _materialise_marketplace(source, Path(temporary))
        market = read_marketplace(folder)
        name = market["name"]
        if name == INLINE_MARKETPLACE:
            raise PluginError("The marketplace name 'inline' is reserved.")
        known = _known_marketplaces()
        if name in known and known[name].get("source") != source:
            raise PluginError(f"A different marketplace named {name!r} is already added; remove it first.")
        if source["source"] == "directory":
            location = folder
        else:
            location = home / "marketplaces" / name
            if location.exists():
                shutil.rmtree(location)
            location.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), location)
    known[name] = {"source": source, "installLocation": str(location), "lastUpdated": _now()}
    _write_json(home / "known_marketplaces.json", known)
    return marketplace_summary(name)


def update_marketplace(name: str) -> dict:
    known = _known_marketplaces()
    if name not in known:
        raise PluginError(f"Marketplace {name!r} is not added.")
    source = known[name]["source"]
    if source.get("source") == "directory":
        read_marketplace(Path(known[name]["installLocation"]))
        known[name]["lastUpdated"] = _now()
        _write_json(plugins_home() / "known_marketplaces.json", known)
        return marketplace_summary(name)
    return add_marketplace(source)


def remove_marketplace(name: str) -> None:
    known = _known_marketplaces()
    entry = known.pop(name, None)
    if entry is None:
        raise PluginError(f"Marketplace {name!r} is not added.")
    location = Path(entry.get("installLocation", ""))
    if location.is_relative_to(plugins_home() / "marketplaces") and location.exists():
        shutil.rmtree(location)
    _write_json(plugins_home() / "known_marketplaces.json", known)


def _marketplace(name: str) -> tuple[dict, Path]:
    known = _known_marketplaces()
    if name not in known:
        raise PluginError(f"Marketplace {name!r} is not added. Add it first.")
    root = Path(known[name]["installLocation"])
    return read_marketplace(root), root


def marketplace_summary(name: str) -> dict:
    known = _known_marketplaces().get(name, {})
    try:
        market, _ = _marketplace(name)
        count, error = len(market["plugins"]), None
        description = market.get("description") or (market.get("metadata") or {}).get("description")
    except PluginError as exc:
        count, error, description = 0, str(exc), None
    source = known.get("source", {})
    label = source.get("repo") or source.get("url") or source.get("path") or ""
    return {"name": name, "source": label, "source_type": source.get("source"), "plugins": count,
            "description": description, "last_updated": known.get("lastUpdated"), "error": error}


def list_marketplaces() -> list[dict]:
    return [marketplace_summary(name) for name in sorted(_known_marketplaces())]


def marketplace_plugins(name: str) -> list[dict]:
    market, _ = _marketplace(name)
    installed = _installed()["plugins"]
    rows = []
    for entry in market["plugins"]:
        pid = plugin_id(entry["name"], name)
        source = entry["source"]
        rows.append({
            "id": pid, "name": entry["name"],
            "display_name": entry.get("displayName") or entry["name"],
            "description": entry.get("description") or "",
            "category": entry.get("category"), "homepage": entry.get("homepage"),
            "author": (entry.get("author") or {}).get("name") if isinstance(entry.get("author"), dict) else entry.get("author"),
            "source_type": "local" if isinstance(source, str) else source.get("source"),
            "installed": pid in installed,
        })
    return rows


def find_in_marketplaces(name: str) -> list[str]:
    hits = []
    for market_name in _known_marketplaces():
        try:
            market, _ = _marketplace(market_name)
        except PluginError:
            continue
        renames = market.get("renames") if isinstance(market.get("renames"), dict) else {}
        target = renames.get(name, name)
        if any(entry["name"] == target for entry in market["plugins"]):
            hits.append(plugin_id(target, market_name))
    return hits


# ─────────────────────────────────────────────────────────────
# Install, update, uninstall
# ─────────────────────────────────────────────────────────────

def install(spec: str, *, enable: bool | None = None, _seen: set | None = None) -> dict:
    """Install ``name@marketplace`` (or a unique ``name``). Plugins whose hooks or
    stdio MCP servers start programs stay disabled until ``enable=True``, so the
    user can review what they run first."""
    name, marketplace = split_id(spec)
    if marketplace is None:
        hits = find_in_marketplaces(name)
        if not hits:
            raise PluginError(f"No added marketplace has a plugin named {name!r}.")
        if len(hits) > 1:
            raise PluginError(f"Several marketplaces have {name!r}: {', '.join(hits)}. Use name@marketplace.")
        name, marketplace = split_id(hits[0])
    market, market_root = _marketplace(marketplace)
    renames = market.get("renames") if isinstance(market.get("renames"), dict) else {}
    name = renames.get(name, name)
    entry = next((item for item in market["plugins"] if item["name"] == name), None)
    if entry is None:
        raise PluginError(f"Marketplace {marketplace!r} has no plugin named {name!r}.")
    pid = plugin_id(name, marketplace)
    seen = _seen if _seen is not None else set()
    if pid in seen:
        return {"id": pid, "status": "already_processing"}
    seen.add(pid)

    home = plugins_home()
    home.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    with tempfile.TemporaryDirectory(dir=home) as temporary:
        folder, hint = _fetch_source(entry["source"], marketplace_root=market_root,
                                     metadata=market.get("metadata") or {}, workdir=Path(temporary))
        manifest, errors = read_manifest(folder)
        if errors:
            raise PluginError("; ".join(errors))
        version = str(manifest.get("version") or entry.get("version") or hint[:12] or _content_hash(folder))
        version = re.sub(r"[^A-Za-z0-9._+-]", "_", version)
        destination = home / "cache" / marketplace / name / version
        if destination.exists():
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(folder, destination, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    warnings += _install_dependencies(destination)
    data_dir(pid).mkdir(parents=True, exist_ok=True)

    installed = _installed()
    installed["plugins"][pid] = [{
        "scope": "user", "installPath": str(destination), "version": version,
        "installedAt": _now(), "lastUpdated": _now(), "gitCommitSha": hint if len(hint) == 40 else None,
        "defaultEnabled": entry.get("defaultEnabled", manifest.get("defaultEnabled", True)) is not False,
        "entry": {k: v for k, v in entry.items() if k != "source"},
    }]
    _write_json(home / "installed_plugins.json", installed)

    plugin = load_plugin(destination, marketplace=marketplace, entry=entry, version=version)
    settings = read_settings()
    enabled_map = settings.setdefault("enabledPlugins", {})
    if enable is None:
        enable = not plugin.runs_code and installed["plugins"][pid][0]["defaultEnabled"]
    enabled_map[pid] = bool(enable) and not plugin.errors
    write_settings(settings)

    dependencies = []
    for dependency in _as_component_list(entry.get("dependencies") or manifest.get("dependencies")):
        dep = dependency if isinstance(dependency, str) else (dependency or {}).get("name")
        if not dep:
            continue
        dep_spec = dep if "@" in dep else plugin_id(dep, marketplace)
        try:
            dependencies.append(install(dep_spec, enable=enable, _seen=seen))
        except PluginError as exc:
            warnings.append(f"dependency {dep_spec} was not installed: {exc}")

    result = (get_plugin(pid) or plugin).summary()
    result.update(status="installed", needs_review=plugin.runs_code and not enable,
                  install_warnings=warnings, dependencies=[d.get("id") for d in dependencies])
    return result


def install_local(path: str) -> dict:
    """Install a plugin folder from disk (copied, like a marketplace install)."""
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise PluginError(f"{folder} is not a folder")
    manifest, errors = read_manifest(folder)
    if errors:
        raise PluginError("; ".join(errors))
    name = str(manifest.get("name") or folder.name)
    known = _known_marketplaces()
    market_name = "local"
    market_root = plugins_home() / "marketplaces" / market_name
    plugins_dir = market_root / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    target = plugins_dir / name
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(folder, target, ignore=shutil.ignore_patterns(".git", "node_modules"), symlinks=True)
    try:
        market = read_marketplace(market_root)
        entries = [e for e in market["plugins"] if e["name"] != name]
    except PluginError:
        entries = []
    entries.append({"name": name, "source": f"./plugins/{name}", "description": manifest.get("description", "")})
    (market_root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (market_root / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": market_name, "owner": {"name": "You"}, "plugins": entries}, indent=2), encoding="utf-8")
    known[market_name] = {"source": {"source": "directory", "path": str(market_root)},
                          "installLocation": str(market_root), "lastUpdated": _now()}
    _write_json(plugins_home() / "known_marketplaces.json", known)
    return install(plugin_id(name, market_name))


def uninstall(pid: str, *, keep_data: bool = False) -> None:
    plugin = get_plugin(pid)
    installed = _installed()
    key = plugin.id if plugin else pid
    records = installed["plugins"].pop(key, None)
    if records is None:
        raise PluginError(f"Plugin {pid} is not installed.")
    _write_json(plugins_home() / "installed_plugins.json", installed)
    for record in records if isinstance(records, list) else [records]:
        location = Path(record.get("installPath", ""))
        if location.is_relative_to(plugins_home() / "cache") and location.exists():
            shutil.rmtree(location)
    settings = read_settings()
    if isinstance(settings.get("enabledPlugins"), dict):
        settings["enabledPlugins"].pop(key, None)
        write_settings(settings)
    if not keep_data:
        shutil.rmtree(data_dir(key), ignore_errors=True)
        (plugins_home() / "config" / f"{_safe_id(key)}.json").unlink(missing_ok=True)


def update(pid: str) -> dict:
    plugin = get_plugin(pid)
    if plugin is None or plugin.marketplace == INLINE_MARKETPLACE:
        raise PluginError(f"Plugin {pid} is not installed from a marketplace.")
    try:
        update_marketplace(plugin.marketplace)
    except PluginError as exc:
        logger.info("marketplace refresh failed: %s", exc)
    return install(plugin.id, enable=plugin.enabled)


def list_plugins() -> list[dict]:
    return [plugin.summary() for plugin in load_all()]
