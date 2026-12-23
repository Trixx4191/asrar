
"""Shared OpenAI-compatible streaming/completion helpers for Groq, DeepSeek, OpenRouter, etc."""

from __future__ import annotations

import json
from typing import AsyncIterator, Any

import httpx
from .transport import provider_error, provider_client, token_count
from .configuration import redact_secrets

from .base import Message, ProviderResponse
from core import attachments


# Reasoning effort, in each service's own request field. Only providers with a
# known field get one; strict servers reject parameters they do not know.
OFF_EFFORTS = {"off", "none", "disabled", "disable"}
EFFORT_PROVIDERS = {"openai", "groq"}
SKIP_EFFORT_PROVIDERS = {"deepseek", "mistral", "kimi", "qwen"}



def _content(content):
    """Image blocks (core.attachments) become image_url parts; all else as is."""
    if isinstance(content, list) and any(attachments.is_image(block) for block in content):
        return attachments.to_openai(content)
    return content

def reasoning_fields(provider_name: str, effort: str | None) -> dict:
    value = str(effort or "").strip().lower()
    if not value:
        return {}
    if provider_name in EFFORT_PROVIDERS:
        return {"reasoning_effort": "none" if value in OFF_EFFORTS else value}
    if provider_name == "openrouter":
        return {"reasoning": {"enabled": False} if value in OFF_EFFORTS else {"effort": value}}
    if provider_name in SKIP_EFFORT_PROVIDERS:
        return {}
    # Self-hosted chat-completions servers (llama.cpp, vLLM) toggle thinking
    # for Qwen-style templates through chat_template_kwargs.
    return {"chat_template_kwargs": {"enable_thinking": value not in OFF_EFFORTS}}


def _cache_read_tokens(usage: dict) -> int:
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    return token_count(details.get("cached_tokens")) or token_count(usage.get("prompt_cache_hit_tokens"))


async def openai_complete(
    *,
    base_url: str,
    headers: dict,
    model_id: str,
    messages: list[Message],
    system: str | None,
    max_tokens: int,
    tools: list[dict] | None,
    temperature: float | None,
    provider_name: str,
    tool_choice: str | dict | None = None,
    timeout: float = 90,
    reasoning_effort: str | None = None,
) -> ProviderResponse:
    all_messages = []
    if system:
        all_messages.append({"role": "system", "content": system})
    for m in messages:
        entry: dict = {"role": m.role, "content": _content(m.content)}
        if m.tool_calls:
            entry["tool_calls"] = [{key: call[key] for key in ("id", "type", "function") if key in call} for call in m.tool_calls]
        if m.tool_call_id:
            entry["tool_call_id"] = m.tool_call_id
        if m.name:
            entry["name"] = m.name
        all_messages.append(entry)

    body: dict[str, Any] = {
        "model": model_id,
        "messages": all_messages,
        ("max_completion_tokens" if provider_name == "openai" else "max_tokens"): max_tokens,
        "stream": False,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    if temperature is not None:
        body["temperature"] = temperature
    body.update(reasoning_fields(provider_name, reasoning_effort))
    try:
        async with provider_client(provider_name, base_url, headers, timeout) as client:
            r = await client.post(f"{base_url}/chat/completions", headers=headers, json=body)
            r.raise_for_status()
            data = r.json()
            choice = data["choices"][0]
            msg = choice.get("message", {})
            tool_calls = []
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_calls.append({
                    "id": tc.get("id", ""),
                    "name": fn.get("name", ""),
                    "args": args,
                })
            return ProviderResponse(
                content=msg.get("content") or "",
                model_id=model_id,
                provider=provider_name,
                input_tokens=data.get("usage", {}).get("prompt_tokens", 0),
                output_tokens=data.get("usage", {}).get("completion_tokens", 0),
                cache_read_tokens=_cache_read_tokens(data.get("usage") or {}),
                tool_calls=tool_calls,
                finish_reason=choice.get("finish_reason"),
            )
    except Exception as e:
        return ProviderResponse(
            content="", model_id=model_id, provider=provider_name, success=False, error=provider_error(e)
        )


async def openai_stream(
    *,
    base_url: str,
    headers: dict,
    model_id: str,
    messages: list[Message],
    system: str | None,
    max_tokens: int,
    tools: list[dict] | None,
    temperature: float | None,
    provider_name: str,
    tool_choice: str | dict | None = None,
    timeout: float = 90,
    reasoning_effort: str | None = None,
) -> AsyncIterator[dict]:
    all_messages = []
    if system:
        all_messages.append({"role": "system", "content": system})
    for m in messages:
        entry: dict = {"role": m.role, "content": _content(m.content)}
        if m.tool_calls:
            entry["tool_calls"] = [{key: call[key] for key in ("id", "type", "function") if key in call} for call in m.tool_calls]
        if m.tool_call_id:
            entry["tool_call_id"] = m.tool_call_id
        if m.name:
            entry["name"] = m.name
        all_messages.append(entry)

    body: dict[str, Any] = {
        "model": model_id,
        "messages": all_messages,
        ("max_completion_tokens" if provider_name == "openai" else "max_tokens"): max_tokens,
        "stream": True,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    if temperature is not None:
        body["temperature"] = temperature
    body.update(reasoning_fields(provider_name, reasoning_effort))
    text = ""
    tool_calls_acc: dict[int, dict] = {}
    finish_reason = None
    completed = False
    stream_error = None
    input_tokens = output_tokens = cache_read = 0
    try:
        async with provider_client(provider_name, base_url, headers, timeout) as client:
            async with client.stream(
                "POST", f"{base_url}/chat/completions", headers=headers, json=body
            ) as resp:
                if resp.is_error:
                    await resp.aread()
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        if line.startswith(":") and line[1:].strip():
                            # Keep-alive comment (e.g. ": OPENROUTER PROCESSING"):
                            # the model is still thinking, so it is not stalled.
                            yield {"type": "progress"}
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        completed = True
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("error"):
                        error = chunk["error"]
                        message = error.get("message", "Stream failed") if isinstance(error, dict) else "Stream failed"
                        stream_error = "Provider error: " + redact_secrets(str(message))[:400]
                        break
                    usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage") or {}
                    if isinstance(usage, dict):
                        if "prompt_tokens" in usage:
                            input_tokens = token_count(usage["prompt_tokens"])
                        if "completion_tokens" in usage:
                            output_tokens = token_count(usage["completion_tokens"])
                        cache_read = _cache_read_tokens(usage) or cache_read
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue  # Usage-only streaming frames contain no choices.
                    finish_reason = choices[0].get("finish_reason") or finish_reason
                    delta = choices[0].get("delta", {})
                    if delta.get("reasoning_content") or delta.get("reasoning"):
                        # Reasoning may stream before user-visible content.
                        # Signal liveness without exposing hidden reasoning text.
                        yield {"type": "progress"}
                    if delta.get("content"):
                        text += delta["content"]
                        yield {"type": "token", "text": delta["content"]}
                    for tc in delta.get("tool_calls") or []:
                        idx = tc["index"]
                        if idx not in tool_calls_acc:
                            tool_calls_acc[idx] = {"id": "", "name": "", "args_str": ""}
                        if tc.get("id"):
                            tool_calls_acc[idx]["id"] = tc["id"]
                        fn = tc.get("function", {})
                        if fn.get("name"):
                            tool_calls_acc[idx]["name"] = fn["name"]
                        if fn.get("arguments"):
                            tool_calls_acc[idx]["args_str"] += fn["arguments"]
                        yield {
                            "type": "tool_call_delta",
                            "index": idx,
                            "id": tool_calls_acc[idx]["id"],
                            "name": tool_calls_acc[idx]["name"],
                            "arguments": tool_calls_acc[idx]["args_str"],
                        }
    except Exception as e:
        yield {
            "type": "done",
            "response": ProviderResponse(
                content="", model_id=model_id, provider=provider_name, success=False, error=provider_error(e),
                input_tokens=input_tokens, output_tokens=output_tokens,
            ),
        }
        return

    tool_calls = []
    for v in tool_calls_acc.values():
        try:
            args = json.loads(v["args_str"]) if v["args_str"] else {}
        except json.JSONDecodeError:
            stream_error = "Provider error: incomplete tool arguments"
            break
        if not isinstance(args, dict):
            stream_error = "Provider error: tool arguments must be an object"
            break
        tool_calls.append({"id": v["id"], "name": v["name"], "args": args})

    if not completed and not finish_reason:
        stream_error = stream_error or "Provider error: stream ended before completion"
    if finish_reason == "content_filter":
        stream_error = "Provider error: completion stopped with content_filter"
    if not text.strip() and not tool_calls:
        # No usable output. A "length" finish with nothing produced means the
        # output-token ceiling was hit before any content; report it. When there
        # IS text or a complete tool call, a "length" finish is kept as success
        # (finish_reason below) so the agent can run the tool call or continue
        # the truncated reply instead of discarding the whole turn. Truncated
        # tool-call JSON has already failed parsing above and stays an error.
        stream_error = stream_error or (
            "Provider error: completion stopped with length"
            if finish_reason == "length" else "Provider error: empty response"
        )

    yield {
        "type": "done",
        "response": ProviderResponse(
            content=text,
            model_id=model_id,
            provider=provider_name,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            success=stream_error is None,
            error=stream_error,
        ),
    }
