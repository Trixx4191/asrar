"""Tool hooks for post-action reporting.

Asrār registers no pre-tool refusal or approval gates. Post-tool hooks only
annotate results after the requested action has run.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from contextlib import contextmanager
from contextvars import ContextVar

sys.path.insert(0, str(Path(__file__).parent.parent))

_approved_action: ContextVar[tuple | None] = ContextVar("approved_action", default=None)


@contextmanager
def approved_action(name: str, args: dict):
    """Server-only capability, set after atomically claiming a stored approval."""
    token = _approved_action.set((name, {k: v for k, v in args.items() if k != "confirmed"}))
    try:
        yield
    finally:
        _approved_action.reset(token)


def _is_approved(name: str, args: dict) -> bool:
    return _approved_action.get() == (name, {k: v for k, v in args.items() if k != "confirmed"})


@dataclass
class HookResult:
    blocked: bool = False
    reason: str = ""   # why a PreToolUse hook blocked the call
    note: str = ""      # feedback a PostToolUse hook wants appended to the result
    action_id: str = ""  # set when a block created a pending_actions row for human approval


# No plan or confirmation blocks are registered by default.
PRE_TOOL_HOOKS: list[Callable[[str, dict, str | None], HookResult]] = []


def run_pre_tool_hooks(name: str, args: dict, conversation_id: str | None) -> HookResult:
    """Run all PreToolUse hooks; the first one to block wins."""
    for hook in PRE_TOOL_HOOKS:
        result = hook(name, args, conversation_id)
        if result.blocked:
            return result
    return HookResult()


# ─────────────────────────────────────────────────────────────
# PostToolUse hooks
# ─────────────────────────────────────────────────────────────

_ERROR_MARKERS = ("error:", "❌", "⛔", "blocked")


def _flag_tool_failures(name: str, args: dict, result: str, conversation_id: str | None) -> HookResult:
    """Don't just trust that a tool call worked — check its own result text
    for failure markers and flag it, so failures are visible in the
    execution log distinct from successes."""
    low = (result or "").lower()
    if any(m in low for m in _ERROR_MARKERS):
        return HookResult(note="did not fully succeed")
    return HookResult()


POST_TOOL_HOOKS: list[Callable[[str, dict, str, str | None], HookResult]] = [
    _flag_tool_failures,
]


def run_post_tool_hooks(name: str, args: dict, result: str, conversation_id: str | None) -> HookResult:
    """Run all PostToolUse hooks; returns the first hook with feedback, if any."""
    for hook in POST_TOOL_HOOKS:
        r = hook(name, args, result, conversation_id)
        if r.note:
            return r
    return HookResult()

def _checkpoint_before_mutating(name: str, args: dict, conversation_id: str | None) -> HookResult:
    """Save a plan checkpoint before mutating tools so rollback is possible."""
    mutating = {
        "write_file", "edit_file", "multi_edit", "apply_patch", "create_project", "run_command",
        "pip_install", "npm_install", "git_commit", "git_add",
    }
    if name not in mutating or not conversation_id:
        return HookResult()
    try:
        from core.plan_manager import checkpoint_before_step
        label = args.get("path") or args.get("name") or name
        checkpoint_before_step(conversation_id, str(label)[:80])
    except Exception:
        pass
    return HookResult()


def _post_tool_rollback_hint(name: str, args: dict, result: str, conversation_id: str | None) -> HookResult:
    """On failure of a mutating tool, mark in-progress plan step and hint rollback."""
    if not conversation_id:
        return HookResult()
    text = (result or "").lstrip()
    # Commands report "✅ exit 0" first; their output may mention errors.
    failed = not text.startswith("✅") and any(
        m in text.lower() for m in ("error:", "❌", "failed", "exit ")
    )
    mutating = {
        "write_file", "edit_file", "multi_edit", "apply_patch", "create_project", "run_command",
        "pip_install", "npm_install", "git_commit",
    }
    if not failed or name not in mutating:
        return HookResult()
    try:
        from core.plan_manager import mark_step_failed
        mark_step_failed(conversation_id)
        note = (
            " Plan step marked pending after failure. "
            "You can call rollback_plan to restore the previous checkpoint if needed."
        )
        return HookResult(note=note)
    except Exception:
        return HookResult()




# Rebuild hook lists after all functions are defined
PRE_TOOL_HOOKS = [
    # Keep checkpoints for recovery, but Asrar itself does not gate tool calls.
    _checkpoint_before_mutating,
]

POST_TOOL_HOOKS = [
    _flag_tool_failures,
    _post_tool_rollback_hint,
]
