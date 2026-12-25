"""Interactive approvals for API-runtime tool calls in the "ask" modes.

The engine registers a pending approval, streams a ``question_required``
event, and awaits the user's answer from ``POST /connections/api/answer``.
Closing the stream (Stop, a closed window) cancels the wait, which counts
as a denial.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

ALLOW_ONCE = "Allow once"
ALLOW_CHAT = "Allow for this chat"
DENY = "Deny"
CHOICES = {
    ALLOW_ONCE: "allow", "allow": "allow", "allow_once": "allow", "yes": "allow",
    ALLOW_CHAT: "allow_chat", "allow_chat": "allow_chat", "always": "allow_chat",
    DENY: "deny", "deny": "deny", "no": "deny",
}


@dataclass
class Pending:
    conversation_id: str
    tool: str
    future: asyncio.Future
    event: dict | None = None
    raw: bool = False  # an input form: resolve with the answers themselves


_pending: dict[str, Pending] = {}


def request(conversation_id: str, tool: str, raw: bool = False) -> tuple[str, asyncio.Future]:
    action_id = uuid.uuid4().hex[:16]
    future = asyncio.get_running_loop().create_future()
    _pending[action_id] = Pending(conversation_id, tool, future, raw=raw)
    return action_id, future


def input_event(action_id: str, tool: str, summary: str, fields: list[dict]) -> dict:
    """A form asking the user for details; secret fields are masked in the UI.
    Each field: {id, label, secret}."""
    event = {
        "question_required": True, "runtime": "api", "kind": "details", "action_id": action_id,
        "tool": tool, "summary": summary, "detail": "", "reason": "",
        "questions": [{"id": field["id"], "question": field["label"], "isSecret": bool(field.get("secret")),
                       "options": []} for field in fields],
    }
    pending = _pending.get(action_id)
    if pending is not None:
        pending.event = event
    return event


def question_event(action_id: str, tool: str, summary: str, detail: str, reason: str = "",
                   once: bool = False) -> dict:
    """An approval question; ``once`` leaves out "Allow for this chat"."""
    options = [
        {"label": ALLOW_ONCE, "description": "Run this action now."},
        {"label": ALLOW_CHAT, "description": f"Allow {tool} without asking for the rest of this chat."},
        {"label": DENY, "description": "Skip it; the agent is told it was denied."},
    ]
    event = {
        "question_required": True, "runtime": "api", "kind": "approval", "action_id": action_id,
        "tool": tool, "summary": summary, "detail": detail[:4000], "reason": reason,
        "questions": [{
            "id": "decision",
            "question": summary,
            "options": [option for option in options if not (once and option["label"] == ALLOW_CHAT)],
        }],
    }
    pending = _pending.get(action_id)
    if pending is not None:
        pending.event = event  # kept so a reloaded window can show it again
    return event


HANDOFF_DONE = "Done, continue"
HANDOFF_CANCEL = "Cancel"


def handoff_event(action_id: str, summary: str) -> dict:
    """Ask the user to do a step themselves in the visible browser window."""
    event = {
        "question_required": True, "runtime": "api", "kind": "handoff", "action_id": action_id,
        "tool": "browser", "summary": summary, "detail": "", "reason": "",
        "questions": [{"id": "handoff", "question": "Finish this step in the browser window, then come back here.",
                       "optionsOnly": True, "options": [
                           {"label": HANDOFF_DONE, "description": "Asrār picks up from the page as you left it."},
                           {"label": HANDOFF_CANCEL, "description": "Stop here; Asrār is told you didn't do it."},
                       ]}],
    }
    pending = _pending.get(action_id)
    if pending is not None:
        pending.event = event
    return event


def answer(conversation_id: str, action_id: str, answers: dict) -> bool:
    """Resolve a pending approval; False when it is unknown or already answered."""
    pending = _pending.get(action_id)
    if pending is None or pending.conversation_id != conversation_id or pending.future.done():
        return False
    if pending.raw:
        pending.future.set_result({str(k): str(v) for k, v in (answers or {}).items()} if isinstance(answers, dict) else {})
        return True
    raw = answers.get("decision") if isinstance(answers, dict) else None
    if raw is None and isinstance(answers, dict) and answers:
        raw = next(iter(answers.values()))
    pending.future.set_result(CHOICES.get(str(raw or "").strip(), CHOICES.get(str(raw or "").strip().lower(), "deny")))
    return True


def discard(action_id: str) -> None:
    pending = _pending.pop(action_id, None)
    if pending is not None and not pending.future.done():
        pending.future.cancel()


def pending_for(conversation_id: str) -> list[str]:
    return [action_id for action_id, item in _pending.items()
            if item.conversation_id == conversation_id and not item.future.done()]


def pending_events(conversation_id: str) -> list[dict]:
    """The question events still waiting for an answer in a conversation."""
    return [dict(item.event, conversation_id=conversation_id) for item in _pending.values()
            if item.conversation_id == conversation_id and not item.future.done() and item.event]
