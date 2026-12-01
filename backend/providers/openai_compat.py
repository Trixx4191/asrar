
"""Shared OpenAI-compatible streaming/completion helpers for Groq, DeepSeek, OpenRouter, etc."""

from __future__ import annotations

import json
from typing import AsyncIterator, Any

import httpx
from .transport import provider_error, provider_client, token_count
from .configuration import redact_secrets

from .base import Message, ProviderResponse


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
) -> ProviderResponse:
    all_messages = []
    if system:
        all_messages.append({"role": "system", "content": system})
    for m in messages:
        entry: dict = {"role": m.role, "content": m.content}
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
    if provider_name == "local-llama":
        # Liquid recommends low-temperature sampling for LFM3. Disable its
        # default reasoning trace so CPU users get a direct answer/tool call.
        body.setdefault("temperature", 0.1)
        body["top_k"] = 50
        body["repeat_penalty"] = 1.1
        body["reasoning_effort"] = "none"
        body["chat_template_kwargs"] = {"enable_thinking": False}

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
) -> AsyncIterator[dict]:
    if provider_name == "local-llama":
        # Local CPU inference can spend a while in prompt prefill or hidden
        # reasoning before it has a user-visible token to stream.
        timeout = max(timeout, 180)
    all_messages = []
    if system:
        all_messages.append({"role": "system", "content": system})
    for m in messages:
        entry: dict = {"role": m.role, "content": m.content}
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
    if provider_name == "local-llama":
        body.setdefault("temperature", 0.1)
        body["top_k"] = 50
        body["repeat_penalty"] = 1.1
        body["reasoning_effort"] = "none"
        body["chat_template_kwargs"] = {"enable_thinking": False}

    text = ""
    tool_calls_acc: dict[int, dict] = {}
    finish_reason = None
    completed = False
    stream_error = None
    input_tokens = output_tokens = 0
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
    if finish_reason == "length":
        # A complete, valid native tool call can still be executed and the
        # agent can finish in the next round. Never accept truncated JSON;
        # it has already failed parsing above.
        if not (provider_name == "local-llama" and tool_calls):
            stream_error = "Provider error: completion stopped with length"
    elif finish_reason == "content_filter":
        stream_error = "Provider error: completion stopped with content_filter"
    if not text.strip() and not tool_calls:
        stream_error = stream_error or "Provider error: empty response"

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
            success=stream_error is None,
            error=stream_error,
        ),
    }
