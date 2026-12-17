"""Skills and slash commands for the agent.

Two sources share one catalog:

* Repository skills: ``skills/<name>/SKILL.md`` in this repository, invoked as
  ``$name`` or ``/name``.
* Plugin skills and commands from enabled Claude Code-format plugins (see
  ``core.plugins``), invoked as ``/plugin:name`` (or ``/name`` when unique).

Skills are Markdown playbooks. They guide the agent; they never bypass its
tool and approval checks. Like Claude Code, a command body may contain
``$ARGUMENTS`` / ``$1``… placeholders and ``!`command``` lines whose output is
inserted before the model sees the text; those commands run only under the
permission rules described in ``expand_shell``.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import shlex
from pathlib import Path

from core import plugins


ROOT = Path(__file__).parent.parent.parent
SKILLS_ROOT = ROOT / "skills"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_QUALIFIED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)*$")
_INVOCATION = re.compile(r"(?<![\w$/])[$/]([A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)*)(?![\w/:-])")
_INLINE_SHELL = re.compile(r"(?<![\w`])!`([^`\n]+)`")
_FENCED_SHELL = re.compile(r"^```!\s*\n(.*?)\n```[ \t]*$", re.MULTILINE | re.DOTALL)
SHELL_TIMEOUT = 30
SHELL_OUTPUT_LIMIT = 10_000


def _frontmatter(text: str) -> dict[str, str]:
    """Front matter of a repository skill, as strings."""
    meta, _ = plugins.parse_markdown(text)
    return {key: value.strip() if isinstance(value, str) else str(value) for key, value in meta.items()}


def _read_repo_skill(path: Path) -> dict | None:
    if not path.is_file() or path.name != "SKILL.md":
        return None
    if not path.resolve().is_relative_to(SKILLS_ROOT.resolve()):
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None

    metadata = _frontmatter(text)
    name = metadata.get("name", "").strip()
    if not _SAFE_NAME.fullmatch(name) or name != path.parent.name or not metadata.get("description"):
        return None

    return {
        "name": name,
        "description": metadata.get("description", "").strip(),
        "path": str(path.relative_to(ROOT)),
        "content": text,
        "source": "asrar",
        "kind": "skill",
        "plugin": None,
        "argument_hint": metadata.get("argument-hint", ""),
        "base_dir": str(path.parent),
        "model_invocable": True,
        "user_invocable": True,
        "allowed_tools": [],
    }


def _plugin_skill(entry: dict) -> dict:
    return {
        "name": entry["name"],
        "description": entry["description"],
        "path": entry["path"],
        "content": entry["body"],
        "source": "plugin",
        "kind": entry["kind"],
        "plugin": entry["plugin"],
        "short": entry["short"],
        "argument_hint": entry["argument_hint"],
        "base_dir": entry["base_dir"],
        "model_invocable": entry["model_invocable"],
        "user_invocable": entry["user_invocable"],
        "allowed_tools": entry["allowed_tools"],
    }


def _repo_skills() -> list[dict]:
    if not SKILLS_ROOT.is_dir():
        return []
    found = []
    for path in sorted(SKILLS_ROOT.glob("*/SKILL.md")):
        skill = _read_repo_skill(path)
        if skill:
            found.append(skill)
    return found


def _all_skills() -> list[dict]:
    return _repo_skills() + [_plugin_skill(entry) for entry in plugins.skill_entries()]


_PUBLIC = ("name", "description", "path", "source", "kind", "plugin", "argument_hint",
           "model_invocable", "user_invocable")


def list_skills(*, include_hidden: bool = False) -> list[dict]:
    """Skill metadata in stable order: repository skills, then plugin skills.

    Skills marked ``disable-model-invocation`` are left out unless
    ``include_hidden`` (the user can still run them by name)."""
    return [
        {key: skill[key] for key in _PUBLIC}
        for skill in _all_skills()
        if include_hidden or skill["model_invocable"]
    ]


def load_skill(name: str) -> dict | None:
    """Load one skill by name: ``name`` (repository skill, else a unique plugin
    skill with that short name) or ``plugin:name``."""
    if not isinstance(name, str):
        return None
    name = name.strip().lstrip("$/")
    if not _QUALIFIED.fullmatch(name):
        return None
    if ":" not in name:
        if _SAFE_NAME.fullmatch(name):
            skill = _read_repo_skill(SKILLS_ROOT / name / "SKILL.md")
            if skill:
                return skill
        matches = [entry for entry in plugins.skill_entries() if entry["short"] == name]
        return _plugin_skill(matches[0]) if len(matches) == 1 else None
    for entry in plugins.skill_entries():
        if entry["name"] == name:
            return _plugin_skill(entry)
    return None


# ─────────────────────────────────────────────────────────────
# Rendering: arguments, variables, shell output
# ─────────────────────────────────────────────────────────────

def _split_arguments(arguments: str) -> list[str]:
    try:
        return shlex.split(arguments)
    except ValueError:
        return arguments.split()


def render(skill: dict, arguments: str = "", *, session_id: str | None = None) -> str:
    """Substitute Claude Code's command placeholders in a skill body."""
    body = skill["content"]
    if skill["source"] == "asrar":
        return body if not arguments else f"{body}\n\nARGUMENTS: {arguments}"
    positional = _split_arguments(arguments)
    had_placeholder = bool(re.search(r"\$(ARGUMENTS|\d)", body))

    def indexed(match):
        index = int(match.group(1))
        return positional[index] if index < len(positional) else ""

    body = re.sub(r"\$ARGUMENTS\[(\d+)\]", indexed, body)
    body = body.replace("$ARGUMENTS", arguments)
    body = re.sub(r"\$(\d)(?!\d)", lambda m: positional[int(m.group(1)) - 1]
                  if 0 < int(m.group(1)) <= len(positional) else "", body)
    plugin = plugins.plugin_for(skill["plugin"])
    if plugin is not None:
        body = plugins.substitute(body, plugin, extra={
            "CLAUDE_SKILL_DIR": skill["base_dir"], "CLAUDE_SESSION_ID": session_id or "",
        })
    if arguments and not had_placeholder:
        body += f"\n\nARGUMENTS: {arguments}"
    return body


def _command_allowed(command: str, allowed_tools: list[str]) -> bool:
    """Does an ``allowed-tools`` list (``Bash``, ``Bash(git status:*)``, …) allow this command?"""
    for rule in allowed_tools:
        match = re.fullmatch(r"\s*Bash(?:\((.*)\))?\s*", rule)
        if not match:
            continue
        pattern = match.group(1)
        if pattern is None or pattern.strip() in {"", "*"}:
            return True
        pattern = pattern.strip()
        if pattern.endswith(":*"):
            prefix = pattern[:-2]
            if command == prefix or command.startswith(prefix + " ") or fnmatch.fnmatchcase(command, prefix + "*"):
                return True
        elif fnmatch.fnmatchcase(command, pattern):
            return True
    return False


async def _run_shell(command: str, cwd: str, env: dict) -> str:
    import os
    process = await asyncio.create_subprocess_shell(
        command, cwd=cwd, env={**os.environ, **env},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=SHELL_TIMEOUT)
    except asyncio.TimeoutError:
        process.kill()
        return f"[command timed out after {SHELL_TIMEOUT}s]"
    text = output.decode("utf-8", "replace").rstrip()
    if len(text) > SHELL_OUTPUT_LIMIT:
        text = text[:SHELL_OUTPUT_LIMIT] + "\n[output truncated]"
    return text


async def expand_shell(text: str, skill: dict, *, permission_mode: str, cwd: str) -> str:
    """Run a command body's ``!`cmd``` and ```` ```! ```` blocks and insert their output.

    A command runs when the permission mode is Full access, or when the
    skill's ``allowed-tools`` front matter allows it (Claude Code's rule).
    Otherwise its place says it was not run."""
    if skill.get("source") != "plugin" or "!" not in text:
        return text
    plugin = plugins.plugin_for(skill.get("plugin") or "")
    env = plugins.plugin_env(plugin, cwd) if plugin else {}
    allowed = skill.get("allowed_tools") or []

    async def run(command: str) -> str:
        command = command.strip()
        if permission_mode in {"read-only"}:
            return f"[not run in read-only mode: {command}]"
        if permission_mode != "full-access" and not _command_allowed(command, allowed):
            return f"[not run: `{command}` needs the command's allowed-tools or Full access]"
        return await _run_shell(command, cwd, env)

    for match in list(_FENCED_SHELL.finditer(text)):
        output = await run(match.group(1))
        text = text.replace(match.group(0), f"```\n{output}\n```", 1)
    for match in list(_INLINE_SHELL.finditer(text)):
        output = await run(match.group(1))
        text = text.replace(match.group(0), output, 1)
    return text


def find_invocations(user_input: str) -> list[tuple[str, str]]:
    """Skills the user named: ``[(name, arguments)]``. A message that starts
    with ``/name`` passes the rest of the message as its arguments."""
    found: list[tuple[str, str]] = []
    stripped = user_input.strip()
    leading = re.match(r"^[$/]([A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)*)(?:\s+(.*))?$",
                       stripped, re.DOTALL)
    if leading:
        found.append((leading.group(1), (leading.group(2) or "").strip()))
    for name in _INVOCATION.findall(user_input):
        if name not in {item[0] for item in found}:
            found.append((name, ""))
    return found


def _skill_header(skill: dict) -> str:
    return f"Base directory for this skill: {skill['base_dir']}\n\n" if skill.get("source") == "plugin" else ""


async def expand_invocations(user_input: str, *, permission_mode: str = "full-access",
                             cwd: str | None = None, session_id: str | None = None) -> list[dict]:
    """Resolve and render the skills named in a message (with shell output)."""
    results = []
    for name, arguments in find_invocations(user_input):
        skill = load_skill(name)
        if not skill or not skill.get("user_invocable", True):
            continue
        text = render(skill, arguments, session_id=session_id)
        text = await expand_shell(text, skill, permission_mode=permission_mode, cwd=cwd or str(Path.cwd()))
        results.append({"name": skill["name"], "content": _skill_header(skill) + text})
    return results


def skill_tool_text(name: str, arguments: str = "", *, session_id: str | None = None) -> tuple[dict | None, str]:
    """``use_skill`` result: the rendered playbook (no shell expansion)."""
    skill = load_skill(name)
    if not skill:
        return None, ""
    return skill, _skill_header(skill) + render(skill, arguments or "", session_id=session_id)


def prompt_context(user_input: str, max_chars: int = 8000,
                   expanded: list[dict] | None = None,
                   auto: list[dict] | None = None) -> tuple[str, list[str]]:
    """Expose descriptions cheaply; load full instructions only on explicit invocation.

    Implicit selection is performed by the main model using use_skill, avoiding
    a second classifier request and avoiding loading unrelated playbooks.
    ``expanded`` comes from ``expand_invocations``; without it, invocations
    are rendered here without shell expansion. ``auto`` holds skills Asrār
    applies on its own for this turn (see ``core.writing_style``).
    """
    catalog = list_skills()
    lines = ["Available workflow skills (load with use_skill before applying):"]
    used = len(lines[0])
    for skill in catalog:
        hint = f" [{skill['argument_hint']}]" if skill.get("argument_hint") else ""
        line = f"- {skill['name']}{hint}: {skill['description'][:240]}"
        if used + len(line) > max_chars:
            lines.append("Additional skills are available through list_skills.")
            break
        lines.append(line)
        used += len(line) + 1
    if expanded is None:
        expanded = []
        for name, arguments in find_invocations(user_input):
            skill = load_skill(name)
            if skill and skill.get("user_invocable", True):
                expanded.append({"name": skill["name"], "content": _skill_header(skill) + render(skill, arguments)})
    loaded = []
    for item in expanded:
        loaded.append(item["name"])
        lines.append(f"\nExplicitly requested skill: {item['name']}\n{item['content']}")
    for item in auto or []:
        if item["name"] in loaded:
            continue
        loaded.append(item["name"])
        lines.append(f"\nSkill applied automatically for this turn: {item['name']}\n{item['content']}")
    return "\n".join(lines), loaded
