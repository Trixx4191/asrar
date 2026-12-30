"""Named subagents: who they are, what they may use, and where they live.

An agent is a Markdown file with front matter, in Claude Code's agent format,
so agents written for Claude Code work here unchanged:

    ---
    name: writer
    description: Writes and edits prose. Use for articles, emails and docs.
    tools: Read, Write, Edit, WebSearch      # omit for every tool
    disallowedTools: run_command              # optional
    model: inherit                            # inherit | auto | <model key> | haiku/sonnet/opus
    maxTurns: 30                              # model/tool rounds
    maxMinutes: 10                            # wall-clock budget
    isolation: worktree                       # optional: work in a git worktree
    color: blue
    ---
    The agent's instructions.

Where they come from, first match wins on a name clash:

    <workspace>/.asrar/agents/*.md      project agents (shared with the repo)
    ~/.asrar/agents/*.md                your agents
    <workspace>/.claude/agents/*.md     Claude Code project agents (read only here)
    ~/.claude/agents/*.md               Claude Code user agents (read only here)
    built-in                            explore, general, writer, coder, researcher, reviewer
    plugins                             "<plugin>:<name>"

Saving a built-in agent writes a copy to ~/.asrar/agents, which then wins;
deleting that copy brings the built-in back.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core import plugins as plugin_store
from core import workspace

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
MAX_PROMPT = 40_000
COLORS = ("gray", "blue", "green", "orange", "purple", "pink", "red", "teal")
ISOLATIONS = ("none", "worktree")

# Asrār tool groups, as the Settings editor offers them.
TOOL_GROUPS: dict[str, dict[str, Any]] = {
    "read": {"label": "Read files", "tools": ["read_file", "list_dir", "search_code", "find_files",
                                             "semantic_search"]},
    "edit": {"label": "Edit files", "tools": ["write_file", "edit_file", "multi_edit", "apply_patch",
                                             "create_project", "send_file"]},
    "commands": {"label": "Run commands", "tools": ["run_command", "run_tests", "execute_code", "git_status",
                                                   "git_diff", "git_log", "git_commit", "list_processes",
                                                   "inspect_process", "kill_process", "pip_install",
                                                   "npm_install", "dev_server"]},
    "web": {"label": "Search the web", "tools": ["web_search", "fetch_page", "download_url"]},
    "browser": {"label": "Use the browser", "tools": ["browser", "browser_action"]},
    "skills": {"label": "Skills", "tools": ["use_skill", "list_skills"]},
    "apps": {"label": "Connected apps", "tools": ["discover_tools"]},
}

_READ = TOOL_GROUPS["read"]["tools"] + ["git_status", "git_diff", "git_log"]

BUILT_IN: list[dict[str, Any]] = [
    {
        "name": "explore", "color": "gray", "model": "inherit", "max_turns": 25, "max_minutes": 6,
        "description": "Fast, read-only search of the workspace. Use it to find where something lives, "
                       "how a feature works, or to survey several areas at once (run a few in parallel).",
        "tools": _READ + ["web_search", "fetch_page"],
        "prompt": "Search efficiently: start broad (find_files, search_code), then read only the parts that "
                  "matter. Report what you found with file paths and line numbers, and say plainly what "
                  "you could not find.",
    },
    {
        "name": "general", "color": "blue", "model": "inherit", "max_turns": 40, "max_minutes": 15,
        "description": "General-purpose agent for a self-contained, multi-step task that needs any tool, "
                       "including edits and commands.",
        "tools": [],
        "prompt": "Work through the task end to end. Check your work before you report.",
    },
    {
        "name": "writer", "color": "purple", "model": "inherit", "max_turns": 25, "max_minutes": 10,
        "description": "Writes and edits prose: articles, posts, emails, product and marketing copy, docs. "
                       "Give it the audience, the voice and what the piece must achieve.",
        "tools": TOOL_GROUPS["read"]["tools"] + TOOL_GROUPS["edit"]["tools"] + ["web_search", "fetch_page",
                                                                               "use_skill", "list_skills"],
        "prompt": "You are a professional writer and editor.\n"
                  "- Write for the stated audience and purpose; if none is given, choose a sensible one and "
                  "say which.\n"
                  "- Lead with what matters. Short sentences, concrete nouns, active verbs. Cut filler, hype "
                  "and stock phrases.\n"
                  "- Keep facts checkable: don't invent figures, quotes or sources. Mark anything that needs "
                  "confirming.\n"
                  "- If asked for a file, write it with write_file and report its path; otherwise return the "
                  "finished text itself.\n"
                  "- End with one line on the choices you made (tone, length, structure).",
    },
    {
        "name": "coder", "color": "green", "model": "inherit", "max_turns": 60, "max_minutes": 20,
        "description": "Implements code changes end to end: reads the code, edits it, runs the tests and "
                       "fixes what fails. Give it the goal, the files if known, and how to verify.",
        "tools": [],
        "prompt": "You are a senior software engineer.\n"
                  "- Read the surrounding code first and follow its conventions.\n"
                  "- Make the smallest change that fully solves the task; no drive-by refactors.\n"
                  "- Verify: run the relevant tests or a direct check, and fix what fails.\n"
                  "- Report the files changed, what you verified and how, and anything left undone.",
    },
    {
        "name": "researcher", "color": "teal", "model": "inherit", "max_turns": 30, "max_minutes": 10,
        "description": "Researches a question on the web and in local files and reports findings with "
                       "sources. Use for market, product, competitor or technical research.",
        "tools": ["web_search", "fetch_page", "browser"] + _READ,
        "prompt": "Research the question from several independent sources. Prefer primary sources and "
                  "recent dates. Report the answer first, then the evidence as a short list with links, and "
                  "flag where sources disagree or are thin.",
    },
    {
        "name": "reviewer", "color": "orange", "model": "inherit", "max_turns": 30, "max_minutes": 10,
        "description": "Reviews code or a document for real problems (bugs, risks, unclear writing) "
                       "and never edits. Give it what to review and what matters most.",
        "tools": _READ + ["run_tests"],
        "prompt": "Review critically. Report only real problems, most serious first, each with where it "
                  "is, why it matters and a concrete fix. Say so if you found nothing serious. Never edit "
                  "files.",
    },
]


# ─────────────────────────────────────────────────────────────
# Places
# ─────────────────────────────────────────────────────────────

def user_dir() -> Path:
    return plugin_store.asrar_home() / "agents"


def project_dir(root: str | Path | None = None) -> Path:
    return Path(root or workspace.current()) / ".asrar" / "agents"


def _sources(root: str | Path | None) -> list[tuple[str, Path, bool]]:
    """(source, folder, editable here) in precedence order."""
    base = Path(root or workspace.current())
    return [
        ("project", project_dir(base), True),
        ("user", user_dir(), True),
        ("claude-project", base / ".claude" / "agents", False),
        ("claude-user", Path.home() / ".claude" / "agents", False),
    ]


# ─────────────────────────────────────────────────────────────
# Parsing
# ─────────────────────────────────────────────────────────────

def _as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _as_int(value, low: int, high: int) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(low, min(high, number))


def _normalize(meta: dict, body: str, *, source: str, path: str | None, editable: bool,
               default_name: str) -> dict | None:
    name = str(meta.get("name") or default_name).strip().lower()
    if not NAME.match(name):
        return None
    color = str(meta.get("color") or "gray").strip().lower()
    isolation = str(meta.get("isolation") or "none").strip().lower()
    return {
        "name": name,
        "short": name,
        "plugin": None,
        "source": source,
        "path": path,
        "editable": editable,
        "description": " ".join(str(meta.get("description") or "").split())[:1000],
        "tools": _as_list(meta.get("tools")),
        "disallowed_tools": _as_list(meta.get("disallowedTools") or meta.get("disallowed-tools")
                                     or meta.get("disallowed_tools")),
        "model": str(meta.get("model") or "inherit").strip() or "inherit",
        "max_turns": _as_int(meta.get("maxTurns") or meta.get("max_turns"), 1, 200),
        "max_minutes": _as_int(meta.get("maxMinutes") or meta.get("max_minutes"), 1, 120),
        "isolation": isolation if isolation in ISOLATIONS else "none",
        "color": color if color in COLORS else "gray",
        "prompt": body.strip()[:MAX_PROMPT],
    }


def _built_in(spec: dict) -> dict:
    return {**_normalize(spec, spec["prompt"], source="built-in", path=None, editable=True,
                         default_name=spec["name"]),
            "tools": list(spec["tools"]), "max_turns": spec["max_turns"], "max_minutes": spec["max_minutes"]}


def _read_folder(folder: Path, source: str, editable: bool) -> list[dict]:
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.md")):
        try:
            if path.stat().st_size > MAX_PROMPT * 2:
                continue
            meta, body = plugin_store.parse_markdown(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        spec = _normalize(meta, body, source=source, path=str(path), editable=editable, default_name=path.stem)
        if spec is not None:
            found.append(spec)
    return found


def _plugin_agents() -> list[dict]:
    try:
        agents = plugin_store.agent_definitions()
    except Exception:
        return []
    return [{**spec, "source": "plugin", "editable": False, "isolation": "none", "color": "gray",
             "max_minutes": None, "model": "inherit"} for spec in agents.values()]


def all_agents(root: str | Path | None = None) -> dict[str, dict]:
    """Every agent by name, highest-precedence definition first."""
    agents: dict[str, dict] = {}
    for source, folder, editable in _sources(root):
        for spec in _read_folder(folder, source, editable):
            agents.setdefault(spec["name"], spec)
    for spec in BUILT_IN:
        built = _built_in(spec)
        if built["name"] in agents:
            agents[built["name"]]["overrides"] = "built-in"
        else:
            agents[built["name"]] = built
    for spec in _plugin_agents():
        agents.setdefault(spec["name"], spec)
    return agents


def resolve(name: str, root: str | Path | None = None) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    agents = all_agents(root)
    if name in agents:
        return agents[name]
    lowered = name.lower()
    if lowered in agents:
        return agents[lowered]
    # A plugin agent named without its plugin prefix, when that is unambiguous.
    matches = [spec for spec in agents.values() if spec.get("plugin") and spec["short"] == name]
    return matches[0] if len(matches) == 1 else None


def catalog(root: str | Path | None = None, max_chars: int = 4000) -> str:
    """The agent list the parent model reads to pick a subagent_type."""
    agents = all_agents(root)
    if not agents:
        return ""
    header = ("Agents you can delegate to with spawn_agent (subagent_type = the name). Each starts with no "
              "memory of this chat, so give it the full task:")
    lines, used = [header], len(header)
    for name, spec in agents.items():
        line = f"- {name}: {spec['description'][:240]}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────
# Saving
# ─────────────────────────────────────────────────────────────

class AgentError(ValueError):
    pass


def _yaml_scalar(value: str) -> str:
    text = str(value).replace("\n", " ").strip()
    if not text or re.search(r"[:#\[\]{}&*!|>'\"%@`,]", text) or text[0] in "-?":
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def render(spec: dict) -> str:
    lines = ["---", f"name: {spec['name']}", f"description: {_yaml_scalar(spec.get('description', ''))}"]
    if spec.get("tools"):
        lines.append("tools: " + ", ".join(spec["tools"]))
    if spec.get("disallowed_tools"):
        lines.append("disallowedTools: " + ", ".join(spec["disallowed_tools"]))
    lines.append(f"model: {_yaml_scalar(spec.get('model') or 'inherit')}")
    if spec.get("max_turns"):
        lines.append(f"maxTurns: {int(spec['max_turns'])}")
    if spec.get("max_minutes"):
        lines.append(f"maxMinutes: {int(spec['max_minutes'])}")
    if spec.get("isolation") == "worktree":
        lines.append("isolation: worktree")
    if spec.get("color") and spec["color"] != "gray":
        lines.append(f"color: {spec['color']}")
    lines.append("---")
    return "\n".join(lines) + "\n" + (spec.get("prompt") or "").strip() + "\n"


def save(data: dict, *, scope: str = "user", previous: str | None = None,
         root: str | Path | None = None) -> dict:
    """Write an agent file; returns the saved definition."""
    name = str(data.get("name") or "").strip().lower()
    if not NAME.match(name):
        raise AgentError("Use a short name: lowercase letters, digits, - or _ (up to 48).")
    description = " ".join(str(data.get("description") or "").split())
    if not description:
        raise AgentError("Describe when to use this agent; the main agent picks agents by their description.")
    prompt = str(data.get("prompt") or "").strip()
    if len(prompt) > MAX_PROMPT:
        raise AgentError("The instructions are too long.")
    spec = _normalize({**data, "name": name, "description": description}, prompt, source=scope,
                      path=None, editable=True, default_name=name)
    spec["tools"] = _as_list(data.get("tools"))
    spec["disallowed_tools"] = _as_list(data.get("disallowed_tools"))
    folder = project_dir(root) if scope == "project" else user_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name}.md"
    existing = all_agents(root).get(name)
    if previous != name and existing and existing["source"] != "built-in":
        raise AgentError(f"An agent named {name} already exists.")
    if previous and previous != name:
        old = resolve(previous, root)
        if old and old.get("path") and old["source"] in {"project", "user"}:
            Path(old["path"]).unlink(missing_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(render(spec), encoding="utf-8")
    tmp.replace(target)
    return resolve(name, root) or spec


def delete(name: str, root: str | Path | None = None) -> dict | None:
    """Delete an agent file. Returns the definition now in effect (a built-in
    that the file overrode), or None."""
    spec = resolve(name, root)
    if spec is None:
        raise AgentError(f"No agent named {name}.")
    if spec["source"] not in {"project", "user"} or not spec.get("path"):
        raise AgentError("Only your own agents can be deleted here.")
    Path(spec["path"]).unlink(missing_ok=True)
    return resolve(name, root)
