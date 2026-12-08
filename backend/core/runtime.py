"""Shared request shaping and usage accounting for buffered and streaming tasks."""
from __future__ import annotations

from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import math
import time

from core import context as context_mgr
from core.tool_catalog import ToolCatalog


def payload_chars(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


@dataclass
class TaskRuntime:
    catalog: ToolCatalog
    external_tools: dict = field(default_factory=dict)
    mcp_status: list[dict] = field(default_factory=list)
    _mcp_stack: AsyncExitStack = field(default_factory=AsyncExitStack, repr=False)
    _mcp_started: bool = field(default=False, repr=False)
    model_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reported_usage_requests: int = 0
    estimated_input_tokens: int = 0
    context_chars_saved: int = 0
    tool_schema_chars: int = 0
    model_ms: float = 0.0
    started_at: float = field(default_factory=time.perf_counter)
    # Per-task execution settings read by tool dispatch and provider calls.
    conversation_id: str | None = None
    model: dict | None = None
    provider_options: dict = field(default_factory=dict)
    permission_mode: str = "full-access"
    depth: int = 0
    subagent_runs: int = 0
    model_key: str | None = None
    latest_plan: list | None = None
    last_reasoning: list | None = None

    async def discover_mcp_tools(self) -> None:
        if not self._mcp_started:
            self._mcp_started = True
            try:
                from core.mcp_tools import connect_tools
                await connect_tools(self, self._mcp_stack)
            except Exception:
                await self._mcp_stack.aclose()
                self._mcp_started = False
                raise
        self.catalog.discover("mcp")

    async def close(self) -> None:
        await self._mcp_stack.aclose()

    def prepare(self, messages: list[dict], system: str) -> tuple[list[dict], list[dict]]:
        prepared = context_mgr.prepare_messages(messages)
        unavailable = [
            f"{item['server']}: {item['reason']}"
            for item in self.mcp_status
            if item.get("status") in {"unavailable", "authorization_required"}
        ]
        if unavailable:
            system += (
                "\n\nSome configured MCP servers are unavailable or require authorization: "
                + "; ".join(unavailable)
                + ". Continue with other tools and report this limitation when relevant."
            )
        schemas = self.catalog.schemas
        old_size = payload_chars(messages)
        new_size = payload_chars(prepared)
        schema_size = payload_chars(schemas)
        self.model_requests += 1
        self.context_chars_saved += max(0, old_size - new_size)
        self.tool_schema_chars += schema_size
        self.estimated_input_tokens += math.ceil((new_size + schema_size + len(system)) / 4)
        return prepared, schemas

    def observe(self, response) -> None:
        incoming = int(getattr(response, "input_tokens", 0) or 0)
        outgoing = int(getattr(response, "output_tokens", 0) or 0)
        self.input_tokens += incoming
        self.output_tokens += outgoing
        self.cache_read_tokens += int(getattr(response, "cache_read_tokens", 0) or 0)
        self.cache_write_tokens += int(getattr(response, "cache_write_tokens", 0) or 0)
        if incoming or outgoing:
            self.reported_usage_requests += 1

    def absorb(self, other: "TaskRuntime") -> None:
        """Add a finished subagent's usage to this task's totals."""
        self.model_requests += other.model_requests
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.reported_usage_requests += other.reported_usage_requests
        self.estimated_input_tokens += other.estimated_input_tokens
        self.context_chars_saved += other.context_chars_saved
        self.tool_schema_chars += other.tool_schema_chars
        self.model_ms += other.model_ms
        self.subagent_runs += 1 + other.subagent_runs

    def summary(self) -> dict:
        return {
            "model_requests": self.model_requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "reported_usage_requests": self.reported_usage_requests,
            "estimated_input_tokens": self.estimated_input_tokens,
            "estimate_method": "request characters / 4; not billable-token accounting",
            "context_chars_saved": self.context_chars_saved,
            "tool_schema_chars": self.tool_schema_chars,
            "active_tools": len(self.catalog.schemas),
            "active_mcp_tools": sum(
                item.operation == "tool" for item in self.external_tools.values()
            ),
            "mcp_servers": sum(item.get("status") == "connected" for item in self.mcp_status),
            "model_ms": round(self.model_ms, 2),
            "total_ms": round((time.perf_counter() - self.started_at) * 1000, 2),
            "subagent_runs": self.subagent_runs,
        }


_current: ContextVar[TaskRuntime | None] = ContextVar("asrar_task_runtime", default=None)


def current() -> TaskRuntime | None:
    return _current.get()


@contextmanager
def task_scope(schemas, **settings):
    state = TaskRuntime(ToolCatalog(schemas), **settings)
    token = _current.set(state)
    budget_token = context_mgr._budget.set(None)
    try:
        yield state
    finally:
        context_mgr._budget.reset(budget_token)
        _current.reset(token)
