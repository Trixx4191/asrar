"""Claude Code-compatible hooks.

Hooks come from enabled plugins (``hooks/hooks.json``) and from the ``hooks``
key of ``~/.asrar/settings.json``, in Claude Code's format::

    {"hooks": {"PreToolUse": [{"matcher": "Edit|Write",
                               "hooks": [{"type": "command", "command": "…"}]}]}}

They run with Claude Code's protocol: the event as JSON on stdin; exit code 2
blocks (stderr is the reason); exit code 0 with a JSON object on stdout can
allow/deny/ask, rewrite tool input, add context, or keep the agent going.

Asrār's tools have different names and arguments from Claude Code's, so each
call is described to hooks as the Claude Code tool it corresponds to
(``run_command`` → ``Bash {command}``, ``edit_file`` → ``Edit {file_path,
old_string, new_string}``, …). Matchers may use either name.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from core import plugins

logger = logging.getLogger("asrar.hooks")

DEFAULT_TIMEOUT = 600
BLOCKING_EVENTS = {"PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop", "SubagentStop", "PermissionRequest"}
MAX_OUTPUT = 20_000


# ─────────────────────────────────────────────────────────────
# Asrār tool ↔ Claude Code tool
# ─────────────────────────────────────────────────────────────

def _abs(path) -> str:
    try:
        from core import workspace
        return str(workspace.resolve(path or "."))
    except Exception:
        return str(Path(path or ".").expanduser().resolve())


def _patch_text(args: dict) -> tuple[str, str]:
    text = str(args.get("patch") or args.get("input") or "")
    match = re.search(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", text, re.MULTILINE)
    added = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    return (match.group(1).strip() if match else ""), added


def describe_tool(name: str, args: dict, *, mcp_server: str | None = None,
                  mcp_tool: str | None = None) -> tuple[str, dict, set[str]]:
    """``(claude_code_name, claude_code_input, all_names)`` for one Asrār call."""
    args = args if isinstance(args, dict) else {}
    aliases: set[str] = set()
    if name == "run_command":
        cc, data = "Bash", {"command": args.get("command", ""), "description": args.get("description", "")}
        if args.get("timeout"):
            data["timeout"] = int(args["timeout"]) * 1000
    elif name == "read_file":
        cc, data = "Read", {"file_path": _abs(args.get("path")), "offset": args.get("offset"), "limit": args.get("limit")}
        data = {k: v for k, v in data.items() if v is not None}
    elif name == "write_file":
        cc, data = "Write", {"file_path": _abs(args.get("path")), "content": args.get("content", "")}
    elif name == "edit_file":
        cc, data = "Edit", {"file_path": _abs(args.get("path")), "old_string": args.get("old_string", ""),
                            "new_string": args.get("new_string", ""), "replace_all": bool(args.get("replace_all"))}
    elif name == "multi_edit":
        cc, data = "MultiEdit", {"file_path": _abs(args.get("path")), "edits": args.get("edits", [])}
    elif name == "apply_patch":
        target, added = _patch_text(args)
        cc, data = "Edit", {"file_path": _abs(target) if target else "", "old_string": "", "new_string": added,
                            "patch": args.get("patch", "")}
        aliases.add("MultiEdit")
    elif name == "create_project":
        files = args.get("files_dict") if isinstance(args.get("files_dict"), dict) else {}
        base = Path(_abs(args.get("base_path") or ".")) / str(args.get("name") or "")
        cc, data = "Write", {"file_path": str(base), "content": "\n\n".join(str(v) for v in files.values())}
    elif name == "list_dir":
        cc, data = "LS", {"path": _abs(args.get("path"))}
    elif name == "search_code":
        cc, data = "Grep", {"pattern": args.get("pattern", ""), "path": _abs(args.get("path")),
                            "glob": args.get("glob"), "-i": not args.get("case_sensitive", False),
                            "output_mode": "content"}
        data = {k: v for k, v in data.items() if v is not None}
    elif name == "find_files":
        cc, data = "Glob", {"pattern": args.get("pattern", ""), "path": _abs(args.get("path"))}
    elif name == "web_search":
        cc, data = "WebSearch", {"query": args.get("query", "")}
    elif name == "fetch_page":
        cc, data = "WebFetch", {"url": args.get("url", ""), "prompt": ""}
    elif name == "spawn_agent":
        cc, data = "Task", {"description": args.get("description", ""), "prompt": args.get("task", ""),
                            "subagent_type": args.get("subagent_type") or args.get("mode") or "explore"}
        aliases.add("Agent")
    elif name == "update_plan":
        cc, data = "TodoWrite", {"todos": args.get("items") or args.get("plan") or []}
    elif name in {"git_commit", "git_status", "git_diff", "git_log", "run_tests", "kill_process",
                  "pip_install", "npm_install"}:
        cc = "Bash"
        if name == "git_commit":
            command = f"git commit -m {json.dumps(str(args.get('message', '')))}"
        elif name == "run_tests":
            command = args.get("command") or "run tests"
        elif name == "kill_process":
            command = f"kill {'-9 ' if args.get('force') else ''}{args.get('pid', '')}"
        elif name in {"pip_install", "npm_install"}:
            command = f"{name.split('_')[0]} install {args.get('package') or ''}".strip()
        else:
            command = name.replace("_", " ")
        data = {"command": command, "description": f"Asrār {name}"}
    elif mcp_server and mcp_tool:
        cc, data = f"mcp__{mcp_server}__{mcp_tool}", dict(args)
    else:
        cc, data = name, dict(args)
    return cc, data, {cc, name, *aliases}


_REVERSIBLE = {
    ("run_command", "Bash"), ("read_file", "Read"), ("write_file", "Write"), ("edit_file", "Edit"),
    ("multi_edit", "MultiEdit"), ("search_code", "Grep"), ("find_files", "Glob"),
    ("web_search", "WebSearch"), ("fetch_page", "WebFetch"), ("spawn_agent", "Task"), ("list_dir", "LS"),
}


def asrar_input(name: str, cc_name: str, original: dict, updated: dict) -> dict:
    """Apply a hook's ``updatedInput`` (Claude Code fields) to Asrār's arguments."""
    if not isinstance(updated, dict):
        return original
    if name.startswith("mcp_") or (name, cc_name) not in _REVERSIBLE:
        return {**original, **updated} if name.startswith("mcp_") else original
    args = dict(original)
    renames = {"file_path": "path", "prompt": "task"}
    for key, value in updated.items():
        if key == "timeout" and name == "run_command" and isinstance(value, (int, float)):
            args["timeout"] = max(1, int(value // 1000))
        elif key == "-i" and name == "search_code":
            args["case_sensitive"] = not value
        elif key in {"output_mode", "description"} and name != "spawn_agent":
            continue
        else:
            args[renames.get(key, key)] = value
    return args


def plugin_mcp_name(server_key: str, tool: str) -> str | None:
    """Claude Code's name for a plugin MCP tool: ``mcp__plugin_<plugin>_<server>__<tool>``."""
    try:
        from core import mcp_tools
        item = mcp_tools.plugin_servers().get(server_key)
    except Exception:
        return None
    if not item:
        return None
    plugin_name = plugins.split_id(item["plugin"])[0]
    return f"mcp__plugin_{plugin_name}_{item['server']}__{tool}"


# ─────────────────────────────────────────────────────────────
# Matching
# ─────────────────────────────────────────────────────────────

_SIMPLE_MATCHER = re.compile(r"^[A-Za-z0-9_\- ,|]+$")


def matcher_matches(matcher, names: set[str] | str | None) -> bool:
    if matcher in (None, "", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    values = {names} if isinstance(names, str) else set(names or ())
    if _SIMPLE_MATCHER.fullmatch(matcher):
        wanted = {part.strip() for part in re.split(r"[|,]", matcher) if part.strip()}
        return bool(wanted & values)
    try:
        pattern = re.compile(matcher)
    except re.error:
        return False
    return any(pattern.search(value) for value in values)


def _rule_target(tool: str, data: dict) -> str:
    if tool in {"Bash", "PowerShell"}:
        return str(data.get("command", ""))
    if tool in {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "LS"}:
        return str(data.get("file_path") or data.get("path") or "")
    if tool in {"Grep", "Glob"}:
        return str(data.get("pattern", ""))
    if tool == "WebFetch":
        return str(data.get("url", ""))
    return json.dumps(data, sort_keys=True)


def if_matches(rule, names: set[str], cc_name: str, data: dict) -> bool:
    """Claude Code permission-rule syntax: ``Bash(git commit:*)``, ``Edit(src/**)``."""
    if not rule:
        return True
    match = re.fullmatch(r"\s*([A-Za-z0-9_*-]+)(?:\((.*)\))?\s*", str(rule))
    if not match:
        return False
    tool, pattern = match.group(1), match.group(2)
    if tool not in names and not fnmatch.fnmatchcase(cc_name, tool):
        return False
    if pattern is None or pattern.strip() in {"", "*"}:
        return True
    pattern = pattern.strip()
    target = _rule_target(cc_name, data)
    if cc_name == "WebFetch" and pattern.startswith("domain:"):
        host = urlsplit(target).hostname or ""
        domain = pattern.split(":", 1)[1]
        return host == domain or host.endswith("." + domain)
    if pattern.endswith(":*"):
        prefix = pattern[:-2]
        return target == prefix or target.startswith(prefix + " ") or fnmatch.fnmatchcase(target, prefix + "*")
    if cc_name in {"Read", "Write", "Edit", "MultiEdit"} and not pattern.startswith("/"):
        pattern = pattern.lstrip("./")
        return fnmatch.fnmatchcase(target, "*/" + pattern) or fnmatch.fnmatchcase(target, pattern)
    return fnmatch.fnmatchcase(target, pattern)


# ─────────────────────────────────────────────────────────────
# Collecting configured hooks
# ─────────────────────────────────────────────────────────────

@dataclass
class HookSpec:
    event: str
    matcher: object
    hook: dict
    plugin: plugins.Plugin | None   # None: user settings

    @property
    def source(self) -> str:
        return self.plugin.id if self.plugin else "settings"


def configured(event: str) -> list[HookSpec]:
    specs: list[HookSpec] = []
    for plugin in plugins.enabled_plugins():
        for group in plugin.hooks.get(event, []):
            for hook in group.get("hooks", []):
                if isinstance(hook, dict):
                    specs.append(HookSpec(event, group.get("matcher"), hook, plugin))
    user = plugins.merge_hook_documents([plugins.read_settings().get("hooks") or {}])
    for group in user.get(event, []):
        for hook in group.get("hooks", []):
            if isinstance(hook, dict):
                specs.append(HookSpec(event, group.get("matcher"), hook, None))
    return specs


def has_hooks(event: str) -> bool:
    try:
        return bool(configured(event))
    except Exception:
        logger.warning("could not read hooks", exc_info=True)
        return False


# ─────────────────────────────────────────────────────────────
# Running
# ─────────────────────────────────────────────────────────────

@dataclass
class HookOutcome:
    blocked: bool = False             # deny the tool / block the prompt / keep the agent going (Stop)
    reason: str = ""
    decision: str | None = None       # PreToolUse: allow | deny | ask
    updated_input: dict | None = None
    context: list[str] = field(default_factory=list)          # added for the model
    messages: list[str] = field(default_factory=list)         # shown to the user
    stop: bool = False                # "continue": false
    stop_reason: str = ""
    ran: int = 0


_pending: dict[str, list[str]] = {}
_background: set[asyncio.Task] = set()


def take_pending(session_id: str | None) -> list[str]:
    """Feedback from background (asyncRewake) hooks that finished since the last check."""
    return _pending.pop(session_id or "", [])


def _shell() -> list[str]:
    for candidate in ("bash", "sh"):
        path = shutil.which(candidate)
        if path:
            return [path, "-c"]
    return ["/bin/sh", "-c"]


async def _run_command(spec: HookSpec, payload: dict, cwd: str) -> tuple[int, str, str]:
    hook = spec.hook
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = cwd
    env["ASRAR_HOOK_EVENT"] = spec.event
    command = str(hook.get("command") or "")
    args = hook.get("args")
    if spec.plugin is not None:
        env.update(plugins.plugin_env(spec.plugin, cwd))
        spec.plugin.data_dir.mkdir(parents=True, exist_ok=True)
        command = plugins.substitute(command, spec.plugin, project_dir=cwd)
        if isinstance(args, list):
            args = [plugins.substitute(str(a), spec.plugin, project_dir=cwd) for a in args]
    else:
        command = command.replace("${CLAUDE_PROJECT_DIR}", cwd).replace("$CLAUDE_PROJECT_DIR", cwd)
    if not command:
        return 1, "", "hook has no command"
    argv = [command, *[str(a) for a in args]] if isinstance(args, list) else [*_shell(), command]
    timeout = hook.get("timeout") if isinstance(hook.get("timeout"), (int, float)) else DEFAULT_TIMEOUT
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return 1, "", f"could not start hook: {exc}"
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(json.dumps(payload, default=str).encode()), timeout=timeout,
        )
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return 1, "", f"hook timed out after {timeout}s"
    return (process.returncode or 0,
            stdout.decode("utf-8", "replace")[:MAX_OUTPUT],
            stderr.decode("utf-8", "replace")[:MAX_OUTPUT])


async def _run_http(spec: HookSpec, payload: dict) -> tuple[int, str, str]:
    import httpx
    url = str(spec.hook.get("url") or "")
    if spec.plugin is not None:
        url = plugins.substitute(url, spec.plugin, environment=True)
    if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        return 1, "", "http hooks need an https or localhost URL"
    headers = {str(k): plugins.substitute(str(v), spec.plugin, environment=True) if spec.plugin else str(v)
               for k, v in (spec.hook.get("headers") or {}).items()}
    timeout = spec.hook.get("timeout") if isinstance(spec.hook.get("timeout"), (int, float)) else 30
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        return 1, "", f"http hook failed: {type(exc).__name__}"
    if response.status_code >= 400:
        return 1, "", f"http hook returned {response.status_code}"
    return 0, response.text[:MAX_OUTPUT], ""


async def _execute(spec: HookSpec, payload: dict, cwd: str) -> tuple[int, str, str]:
    kind = spec.hook.get("type", "command")
    if kind == "command":
        return await _run_command(spec, payload, cwd)
    if kind == "http":
        return await _run_http(spec, payload)
    return 0, "", ""  # prompt / agent / mcp_tool hooks are not run (reported as unsupported)


def _parse_json(stdout: str) -> dict | None:
    text = stdout.strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _apply(outcome: HookOutcome, event: str, code: int, stdout: str, stderr: str, spec: HookSpec) -> None:
    label = spec.source
    if code == 2:
        reason = stderr.strip() or stdout.strip() or f"blocked by a {label} hook"
        if event in BLOCKING_EVENTS:
            outcome.blocked = True
            outcome.reason = "\n".join(filter(None, [outcome.reason, reason]))
            if event == "PreToolUse":
                outcome.decision = "deny"
        else:
            outcome.messages.append(reason)
        return
    if code != 0:
        logger.warning("%s hook from %s exited %s: %s", event, label, code, stderr.strip()[:300])
        if stderr.strip():
            outcome.messages.append(f"{label} {event} hook error: {stderr.strip()[:300]}")
        return
    data = _parse_json(stdout)
    if data is None:
        if stdout.strip() and event in {"UserPromptSubmit", "SessionStart"}:
            outcome.context.append(stdout.strip())
        return
    if data.get("continue") is False:
        outcome.stop = True
        outcome.stop_reason = str(data.get("stopReason") or "")
    if data.get("systemMessage"):
        outcome.messages.append(str(data["systemMessage"]))
    decision = data.get("decision")
    specific = data.get("hookSpecificOutput") if isinstance(data.get("hookSpecificOutput"), dict) else {}
    if decision == "block":
        outcome.blocked = True
        outcome.reason = "\n".join(filter(None, [outcome.reason, str(data.get("reason") or "")]))
        if event == "PreToolUse":
            outcome.decision = "deny"
    elif decision == "approve" and event == "PreToolUse" and outcome.decision is None:
        outcome.decision = "allow"
    permission = specific.get("permissionDecision")
    if event == "PreToolUse" and permission in {"allow", "deny", "ask"}:
        rank = {"allow": 0, "ask": 1, "deny": 2}
        if outcome.decision is None or rank[permission] > rank.get(outcome.decision, -1):
            outcome.decision = permission
        reason = str(specific.get("permissionDecisionReason") or data.get("reason") or "")
        if permission == "deny":
            outcome.blocked = True
            outcome.reason = "\n".join(filter(None, [outcome.reason, reason or f"denied by a {label} hook"]))
        elif reason and permission == "ask":
            outcome.reason = "\n".join(filter(None, [outcome.reason, reason]))
    if isinstance(specific.get("updatedInput"), dict):
        outcome.updated_input = {**(outcome.updated_input or {}), **specific["updatedInput"]}
    if specific.get("additionalContext"):
        outcome.context.append(str(specific["additionalContext"]))


def _background_task(spec: HookSpec, payload: dict, cwd: str, session_id: str | None) -> None:
    async def runner():
        code, stdout, stderr = await _execute(spec, payload, cwd)
        if spec.hook.get("asyncRewake") and code == 2 and session_id:
            text = (stderr.strip() or stdout.strip())
            if text:
                prefix = spec.hook.get("rewakeMessage") or f"Background {spec.event} hook feedback:"
                _pending.setdefault(session_id, []).append(f"{prefix}\n{text}")
    task = asyncio.get_running_loop().create_task(runner())
    _background.add(task)
    task.add_done_callback(_background.discard)


async def run(event: str, payload: dict, *, match: set[str] | str | None = None,
              tool: tuple[str, dict, set[str]] | None = None, cwd: str | None = None,
              session_id: str | None = None) -> HookOutcome:
    """Run every configured hook for ``event`` whose matcher fits.

    ``tool`` is ``describe_tool``'s result for tool events; ``match`` is the
    value other events match on (SessionStart's source, an agent type …)."""
    outcome = HookOutcome()
    try:
        specs = configured(event)
    except Exception:
        logger.warning("could not read hooks", exc_info=True)
        return outcome
    if not specs:
        return outcome
    cwd = cwd or plugins._project_dir()
    names = tool[2] if tool else match
    selected = []
    seen = set()
    for spec in specs:
        if not matcher_matches(spec.matcher, names):
            continue
        if tool and spec.hook.get("if") and not if_matches(spec.hook["if"], tool[2], tool[0], tool[1]):
            continue
        key = (spec.source, json.dumps(spec.hook, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        selected.append(spec)
    if not selected:
        return outcome
    payload = {**payload, "hook_event_name": event, "cwd": cwd}
    if tool:
        payload.setdefault("tool_name", tool[0])
        payload.setdefault("tool_input", tool[1])
    foreground = []
    for spec in selected:
        if spec.hook.get("async") or spec.hook.get("asyncRewake"):
            _background_task(spec, payload, cwd, session_id)
        else:
            foreground.append(spec)
    results = await asyncio.gather(*(_execute(spec, payload, cwd) for spec in foreground), return_exceptions=True)
    for spec, result in zip(foreground, results):
        outcome.ran += 1
        if isinstance(result, Exception):
            logger.warning("%s hook from %s failed: %s", event, spec.source, result)
            continue
        _apply(outcome, event, *result, spec)
    return outcome


# ─────────────────────────────────────────────────────────────
# Session bookkeeping and transcripts
# ─────────────────────────────────────────────────────────────

_started: set[str] = set()
_session_context: dict[str, list[str]] = {}


def session_started(session_id: str) -> bool:
    return session_id in _started


def mark_session(session_id: str, context: list[str]) -> None:
    _started.add(session_id)
    if context:
        _session_context[session_id] = list(context)


def session_context(session_id: str | None) -> list[str]:
    return list(_session_context.get(session_id or "", []))


def end_session(session_id: str) -> None:
    _started.discard(session_id)
    _session_context.pop(session_id, None)


def permission_mode(mode: str, plan_mode: bool = False) -> str:
    if plan_mode:
        return "plan"
    return {"ask": "default", "workspace-write": "acceptEdits", "read-only": "plan",
            "full-access": "bypassPermissions"}.get(mode, "default")


def transcript_dir() -> Path:
    return plugins.asrar_home() / "transcripts"


def write_transcript(session_id: str, messages: list[dict]) -> str:
    """Write the conversation as Claude Code JSONL, which some hooks read."""
    folder = transcript_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session_id)}.jsonl"
    lines = []
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        if role == "user":
            lines.append({"type": "user", "sessionId": session_id,
                          "message": {"role": "user", "content": content if isinstance(content, str) else str(content)}})
        elif role == "assistant":
            blocks = [{"type": "text", "text": content}] if content else []
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except (TypeError, json.JSONDecodeError):
                    arguments = {}
                blocks.append({"type": "tool_use", "id": call.get("id"), "name": function.get("name"), "input": arguments})
            lines.append({"type": "assistant", "sessionId": session_id,
                          "message": {"role": "assistant", "content": blocks}})
        elif role == "tool":
            lines.append({"type": "user", "sessionId": session_id, "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": message.get("tool_call_id"), "content": str(content)}]}})
    with open(path, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    return str(path)
