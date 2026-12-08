"""Per-task detection of repeated tool work without new observations."""

from __future__ import annotations

import hashlib
import json


STALLED_TOOL_RESPONSE = (
    "Stopped because the same tool calls kept returning identical results in a repeating loop. "
    "This task is incomplete; repeated work was stopped to avoid wasting time and compute."
)

# A loop is the same sequence of 1..MAX_CYCLE rounds repeated REPEATS times in
# a row: A A A, A B A B A B, or A B C A B C A B C.
MAX_CYCLE = 3
REPEATS = 3


class ToolProgressGuard:
    """Stop when tool rounds repeat in a cycle with identical inputs and results.

    Tool ids and assistant narration change even when a model repeats the
    same work. Compare actual inputs and full results instead. Changed
    arguments, an intervening edit, or a changing poll result breaks the
    cycle. Callers reset the guard after state-changing tools. Keep one
    instance per task attempt, never per conversation.
    """

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        """Forget prior observations after externally detected progress."""
        self._history: list[bytes] = []

    def stalled(self, tool_calls: list[dict], results: list[str]) -> bool:
        observed = [(call["name"], call["args"], result)
                    for call, result in zip(tool_calls, results)]
        fingerprint = hashlib.sha256(
            json.dumps(observed, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).digest()
        self._history.append(fingerprint)
        del self._history[:-MAX_CYCLE * REPEATS]
        for period in range(1, MAX_CYCLE + 1):
            window = self._history[-period * REPEATS:]
            if len(window) == period * REPEATS and all(
                window[index] == window[index % period] for index in range(len(window))
            ):
                return True
        return False

    def observe(self, name: str, args: dict, result: str) -> bool:
        """Observe one native tool result with the same semantics as a round."""
        return self.stalled([{"name": name, "args": args}], [result])
