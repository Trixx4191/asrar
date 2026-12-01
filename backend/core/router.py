"""
Model Router
Given a classified task, picks the best free model to handle it.
Falls back gracefully if a model is unavailable.
Supports hybrid classification with conversation context.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from dataclasses import dataclass

from core.classifier import classify_task, classify_task_async, ClassifiedTask
from core.local_model import LOCAL_MODELS


CONFIG_PATH = Path(__file__).parent.parent.parent / "config" / "models.json"


@dataclass
class RoutingDecision:
    task_type: str
    selected_model_key: str
    selected_model: dict
    fallback_chain: list[str]
    reason: str
    sticky: bool = False
    classification_source: str = "keyword"
    confidence: float = 0.5
    explicit_intent: bool = False


def load_registry() -> dict:
    with open(CONFIG_PATH, "r") as f:
        return json.load(f)


def get_available_models(registry: dict) -> set[str]:
    from providers.configuration import connection_config, setting
    available: set[str] = set()
    for key, model in registry["models"].items():
        if not model.get("enabled", True):
            continue
        try:
            config = connection_config(model.get("provider", ""), model)
        except ValueError:
            continue
        if config["local"]:
            model_file = LOCAL_MODELS.get(key)
            if model_file is not None and not model_file.is_file():
                continue
            available.add(key)
        elif setting(config["api_key_env"]).strip():
            available.add(key)

    return available


def _build_decision(
    task: ClassifiedTask,
    registry: dict,
    available: set[str],
    force_model: str | None = None,
) -> RoutingDecision:
    if force_model:
        if force_model in registry["models"] and force_model in available:
            model = registry["models"][force_model]
            return RoutingDecision(
                task_type=task.task_type,
                selected_model_key=force_model,
                selected_model=model,
                fallback_chain=[],
                reason="Manually selected by user",
                classification_source=task.source,
                confidence=task.confidence,
                explicit_intent=task.explicit_intent,
            )
        raise RuntimeError(f"Selected model '{force_model}' is disabled, unknown, or missing its API key")

    # A saved connection that failed its probe must not become an automatic
    # routing candidate merely because a key is nonempty. Manual selection
    # remains possible for diagnosing a repaired connection.
    configured = available
    available = {
        key for key in available
        if registry["models"][key].get("provider") == "local-llama"
        or registry["models"][key].get("validation", {}).get("status")
        not in {"failed", "timeout", "tool_calling_unverified"}
    }
    if configured and not available:
        raise RuntimeError("Configured models failed validation. Use Models → Test after fixing the connection")

    task_map = registry["task_model_map"]
    preferred = task_map.get(task.task_type, task_map.get("general", []))

    all_available = sorted(
        [k for k in available],
        key=lambda k: (-registry["models"][k].get("priority", 0), k),
    )

    fallback_chain: list[str] = []
    for m in preferred:
        if m in available:
            fallback_chain.append(m)
    for m in all_available:
        if m not in fallback_chain:
            fallback_chain.append(m)

    if not fallback_chain:
        raise RuntimeError("No available models found. Check your API keys in .env")

    selected_key = fallback_chain[0]
    selected_model = registry["models"][selected_key]

    reason = (
        f"Task classified as '{task.task_type}' "
        f"(confidence: {task.confidence}, source: {task.source}). "
        f"'{selected_model['display_name']}' is the top model for this task type."
    )
    if task.reason:
        reason += f" Classifier note: {task.reason}"

    return RoutingDecision(
        task_type=task.task_type,
        selected_model_key=selected_key,
        selected_model=selected_model,
        fallback_chain=fallback_chain[1:],
        reason=reason,
        classification_source=task.source,
        confidence=task.confidence,
        explicit_intent=task.explicit_intent,
    )


def route(user_input: str, force_model: str | None = None) -> RoutingDecision:
    """Sync route (keyword-only classification). Kept for backward compatibility."""
    registry = load_registry()
    available = get_available_models(registry)
    task = classify_task(user_input)
    return _build_decision(task, registry, available, force_model)


async def route_async(
    user_input: str,
    force_model: str | None = None,
    history: list[dict] | None = None,
) -> RoutingDecision:
    """Async route with hybrid classification + conversation context."""
    registry = load_registry()
    available = get_available_models(registry)
    task = classify_task(user_input) if force_model else await classify_task_async(user_input, history=history)
    return _build_decision(task, registry, available, force_model)
