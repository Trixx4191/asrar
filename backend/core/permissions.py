"""Permission modes for API-runtime tool calls.

Every tool belongs to one class:

* ``read``  inspects state (files, git, web, processes) without changing it
* ``write`` changes files or Asrār's own configuration
* ``exec``  runs programs, whose effects cannot be known in advance

A mode turns a class into an action: run it, run it inside the bubblewrap
sandbox, ask the user, or refuse. The decision is made by the engine before
a tool runs, never by the model.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from core import self_guard, workspace

READ, WRITE, EXEC = "read", "write", "exec"

READ_TOOLS = {
    "read_file", "list_dir", "search_code", "find_files", "semantic_search",
    "git_status", "git_diff", "git_log", "list_skills", "use_skill", "list_models",
    "test_model", "web_search", "fetch_page", "diagnose_system", "list_processes",
    "inspect_process", "update_plan", "rollback_plan", "discover_tools", "spawn_agent",
    "browser",  # looking at pages; acting on them is browser_action
    "request_details",  # asks the user; their answer is the approval
}
WRITE_TOOLS = {
    "write_file", "edit_file", "multi_edit", "apply_patch", "create_project",
    "download_url", "git_commit", "register_model", "configure_model",
}
EXEC_TOOLS = {
    "run_command", "run_tests", "execute_code", "pip_install", "npm_install", "kill_process",
    "browser_action", "dev_server",
    "manage_routine",  # sets up work that runs later without the user
}
# Commands that can run inside the bubblewrap sandbox.
SANDBOXABLE = {"run_command", "run_tests", "execute_code"}
# Changes to Asrār's own model registry, not to the workspace.
CONFIG_TOOLS = {"register_model", "configure_model"}

MODE_LABELS = {
    "read-only": "Read only",
    "ask": "Ask",
    "workspace-write": "Workspace write",
    "full-access": "Full access",
}


def tool_class(name: str) -> str:
    if name in READ_TOOLS:
        return READ
    if name in WRITE_TOOLS:
        return WRITE
    return EXEC  # run_command, packages, and unknown/MCP tools


@dataclass
class Decision:
    action: str                 # "allow", "ask" or "deny"
    reason: str = ""
    sandbox: str | None = None  # None, "read-only" or "workspace-write"
    once: bool = False          # protects Asrār itself: ask every time, never "for this chat"


@dataclass
class Grants:
    """Tools the user allowed for the rest of one conversation."""
    tools: set[str] = field(default_factory=set)


_grants: dict[str, Grants] = {}


def grant_for_chat(conversation_id: str | None, tool: str) -> None:
    if conversation_id:
        _grants.setdefault(conversation_id, Grants()).tools.add(tool)


def chat_grants(conversation_id: str | None) -> set[str]:
    return set(_grants.get(conversation_id or "", Grants()).tools)


def clear_grants(conversation_id: str) -> None:
    _grants.pop(conversation_id, None)


_PATCH_PATH = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.MULTILINE)


def write_targets(name: str, args: dict) -> list[Path]:
    """Paths a write tool will change, resolved against the workspace."""
    if name in {"write_file", "edit_file", "multi_edit"}:
        return [workspace.resolve(args.get("path"))]
    if name == "create_project":
        base = workspace.resolve(args.get("base_path") or ".")
        return [base / str(args.get("name") or "")]
    if name == "download_url":
        return [workspace.resolve(args.get("path") or ".")]
    if name == "git_commit":
        return [workspace.resolve(args.get("path") or ".")]
    if name == "apply_patch":
        text = str(args.get("patch") or args.get("input") or "")
        return [workspace.resolve(next(group for group in match.groups() if group).strip())
                for match in _PATCH_PATH.finditer(text)]
    return []


def _writable(path: Path, root: Path) -> bool:
    return workspace.is_inside(path, root) or workspace.is_inside(path, tempfile.gettempdir())


def describe(name: str, args: dict) -> str:
    """One-line description of a pending action for approval prompts."""
    if name == "run_command":
        return f"Run command: {args.get('command', '')}"
    if name == "execute_code":
        return f"Run {args.get('language', 'python')} code ({len(str(args.get('code', '')))} characters)"
    if name == "run_tests":
        return f"Run tests{': ' + args['command'] if args.get('command') else ''} in {args.get('path') or 'the workspace'}"
    if name in {"pip_install", "npm_install"}:
        return f"{name.replace('_', ' ')} {args.get('package') or '(project dependencies)'}"
    if name == "kill_process":
        return f"{'Kill' if args.get('force') else 'Terminate'} process {args.get('pid')}"
    if name in WRITE_TOOLS:
        targets = write_targets(name, args)
        where = ", ".join(workspace.display(path) for path in targets[:4]) or "Asrār settings"
        verb = {"write_file": "Write", "edit_file": "Edit", "multi_edit": "Edit", "apply_patch": "Patch",
                "create_project": "Create project", "download_url": "Download to",
                "git_commit": "Commit in"}.get(name, name)
        return f"{verb} {where}"
    return f"Call {name}"


def decide(mode: str, name: str, args: dict, *, conversation_id: str | None = None,
           sandbox_available: bool = False, cwd: str | None = None) -> Decision:
    """Decide what happens to one tool call under ``mode``.

    ``cwd`` is the directory the chat's shell is in, for commands."""
    kind = tool_class(name)
    if kind == READ:
        return Decision("allow")
    if mode != "read-only":  # read-only already blocks or sandboxes every change
        danger = self_guard.check(name, args, cwd)
        if danger:
            return Decision("ask", danger, once=True)
    if mode == "full-access":
        return Decision("allow")
    if name in chat_grants(conversation_id):
        return Decision("allow", "allowed for this chat")
    root = workspace.current()
    if mode == "read-only":
        if kind == EXEC and name in SANDBOXABLE and sandbox_available:
            return Decision("allow", "read-only sandbox", sandbox="read-only")
        what = "change files" if kind == WRITE else "run programs"
        hint = "" if sandbox_available or name not in SANDBOXABLE else " (bubblewrap is not installed, so commands cannot run in a read-only sandbox)"
        return Decision("deny", f"Read-only mode does not allow tools that {what}{hint}. "
                                "Explain what you would do, or ask the user to change the permission mode.")
    if mode == "ask":
        return Decision("ask", describe(name, args))
    # workspace-write
    if kind == WRITE:
        if name in CONFIG_TOOLS:
            return Decision("allow", "Asrār model settings")
        targets = write_targets(name, args)
        outside = [path for path in targets if not _writable(path, root)]
        if targets and not outside:
            return Decision("allow")
        where = ", ".join(str(path) for path in outside[:3]) or "an unknown location"
        return Decision("ask", f"{describe(name, args)} (outside the workspace: {where})")
    if name in SANDBOXABLE and sandbox_available:
        return Decision("allow", "workspace sandbox", sandbox="workspace-write")
    return Decision("ask", describe(name, args))
