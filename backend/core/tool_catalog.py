"""Task-sized native tool menus with explicit discovery for every capability."""
from __future__ import annotations

GROUPS = {
    "files": {"read_file", "list_dir", "write_file", "edit_file", "multi_edit", "apply_patch", "create_project", "send_file"},
    "code": {"search_code", "find_files", "run_command", "run_tests", "execute_code", "semantic_search"},
    "web": {"web_search", "fetch_page", "download_url", "search_dark_web"},
    "browser": {"browser", "browser_action", "dev_server", "request_details"},
    "automation": {"manage_routine"},
    "git": {"git_status", "git_diff", "git_log", "git_commit"},
    "system": {"diagnose_system", "list_processes", "inspect_process", "kill_process", "run_command"},
    "packages": {"pip_install", "npm_install"},
    "models": {"list_models", "register_model", "configure_model", "test_model"},
    "skills": {"list_skills", "use_skill"},
    "mcp": set(),
    "planning": {"update_plan", "rollback_plan"},
    "agents": {"spawn_agent"},
}
DISCOVERY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "discover_tools",
        "description": "Enable additional native tools for this task. Choose a category when the current menu lacks a capability; all exposes the complete catalog. Discovery does not execute actions or grant permission.",
        "parameters": {
            "type": "object",
            "properties": {"category": {"type": "string", "enum": [*GROUPS, "all"]}},
            "required": ["category"],
        },
    },
}

LOCAL_GENERAL_CODING_TOOLS = {
    "read_file", "list_dir", "write_file", "edit_file",
    "search_code", "find_files", "run_tests", "run_command",
    "discover_tools", "use_skill",
}
LOCAL_SHELL_TOOLS = {"run_command", "pip_install", "npm_install", "discover_tools", "use_skill"}

# The default menus carry only the tools a task reaches for first. Heavier,
# occasional capabilities — browsing, subagents, routines — stay one
# discover_tools call away, so every hosted turn sends a smaller tool payload
# (less latency on the model's prefill, fewer input tokens billed) without
# losing any capability.
PROFILES = {
    "coding": {"files", "code", "planning"},
    "document_work": {"files", "planning"},
    "web_research": {"web", "browser"},
    "pc_diagnosis": {"system"},
    "shell_automation": {"code", "packages", "planning"},
    "analysis": {"files", "code"},
    "summarization": set(),
    "fast_chat": set(),
    "deep_reasoning": set(),
    "multimodal": {"files"},
    "general": {"files", "code", "planning"},
}


class ToolCatalog:
    """A per-task menu, never a global mutable tool list or security boundary."""

    def __init__(self, schemas: list[dict]):
        self._schemas = schemas
        self._by_name = {item["function"]["name"]: item for item in schemas}
        self._dynamic_schemas: list[dict] = []
        self._dynamic_groups: dict[str, set[str]] = {}
        self.enabled = {"discover_tools", "use_skill"}
        # Hidden for this task regardless of discovery (plan mode, read-only
        # mode, subagents). Permission checks still run for any call.
        self.blocked: set[str] = set()

    def configure(self, task_type: str, *, reset: bool = False) -> None:
        if reset:
            self.enabled = {"discover_tools", "use_skill"}
        if task_type == "pc_diagnosis":
            # The system diagnostic tool already covers CPU, RAM, disk,
            # processes, and crash modes. Load process-control and shell tools
            # only if the agent discovers that the particular task needs them.
            self.enabled.add("diagnose_system")
            return
        for category in PROFILES.get(task_type, PROFILES["general"]):
            self.enabled.update(GROUPS[category])

    def configure_local_general(self, *, reset: bool = False) -> None:
        if reset:
            self.enabled = {"discover_tools", "use_skill"}
        self.enabled.update(LOCAL_GENERAL_CODING_TOOLS)

    def configure_local_shell(self, *, reset: bool = False) -> None:
        if reset:
            self.enabled = {"discover_tools", "use_skill"}
        self.enabled.update(LOCAL_SHELL_TOOLS)

    @property
    def schemas(self) -> list[dict]:
        # Retain catalog order so unchanged menus have a stable cache prefix.
        return [
            schema for schema in [*self._schemas, *self._dynamic_schemas]
            if schema["function"]["name"] in self.enabled and schema["function"]["name"] not in self.blocked
        ]

    def add_dynamic_tools(self, category: str, schemas: list[dict]) -> None:
        if category not in GROUPS:
            raise ValueError(f"unknown dynamic tool category: {category}")
        names = self._dynamic_groups.setdefault(category, set())
        for schema in schemas:
            name = schema["function"]["name"]
            if name in self._by_name:
                raise ValueError(f"duplicate tool name: {name}")
            self._dynamic_schemas.append(schema)
            self._by_name[name] = schema
            names.add(name)

    @property
    def known_tool_names(self) -> set[str]:
        return set(self._by_name)

    def discover(self, category: str) -> str:
        if category != "all" and category not in GROUPS:
            return "Error: unknown tool category. Choose: " + ", ".join([*GROUPS, "all"])
        names = set(self._by_name) if category == "all" else (
            GROUPS[category] | self._dynamic_groups.get(category, set())
        )
        self.enabled.update(names)
        lines = ["These tools are now available for native calls:"]
        for schema in self.schemas:
            fn = schema["function"]
            if fn["name"] in names:
                lines.append(f"- {fn['name']}: {fn['description'].splitlines()[0][:120]}")
        return "\n".join(lines)
