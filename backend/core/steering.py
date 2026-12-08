"""Messages the user sends while an API-runtime task is still running.

``POST /chat/steer`` queues a message; the engine injects queued messages at
the next round boundary (after the current tool results, before the next
model call), and also before accepting a final answer, so nothing queued
is lost when the model was about to stop.
"""

from __future__ import annotations

from collections import defaultdict

MAX_QUEUED = 20
_queues: dict[str, list[str]] = defaultdict(list)
_active: dict[str, int] = defaultdict(int)


def begin(conversation_id: str | None) -> None:
    if conversation_id:
        _active[conversation_id] += 1


def end(conversation_id: str | None) -> list[str]:
    """Finish a run; returns messages that arrived too late to be injected."""
    if not conversation_id:
        return []
    _active[conversation_id] -= 1
    if _active[conversation_id] > 0:
        return []
    _active.pop(conversation_id, None)
    return _queues.pop(conversation_id, [])


def running(conversation_id: str) -> bool:
    return _active.get(conversation_id, 0) > 0


def push(conversation_id: str, message: str) -> bool:
    if not running(conversation_id) or len(_queues[conversation_id]) >= MAX_QUEUED:
        return False
    _queues[conversation_id].append(message)
    return True


def take(conversation_id: str | None) -> list[str]:
    if not conversation_id:
        return []
    return _queues.pop(conversation_id, [])


def as_user_message(messages: list[str]) -> dict:
    text = "\n\n".join(messages)
    return {"role": "user", "content": (
        "[Message from the user, sent while you were working. Take it into account now; "
        "it may change or add to the task.]\n" + text
    )}
