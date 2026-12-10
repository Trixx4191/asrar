"""Asrār-Brain: a small, relevant slice of the user's Obsidian vault for the model's context.

The runtime surface lives in `session`; callers use it as `brain.context(...)` and friends.
"""
from .session import attach, build, context, end_turn, on_error, on_file, on_tool

__all__ = ["attach", "build", "context", "end_turn", "on_error", "on_file", "on_tool"]
