"""Google Provider — Gemini with native SSE streaming + function calling"""

from __future__ import annotations

import os
import json
from typing import AsyncIterator

import httpx
from .transport import provider_error, provider_client, token_count

from .base import BaseProvider, Message, ProviderResponse, ProviderCapabilities
from core import attachments


OFF_EFFORTS = {"off", "none", "disabled", "disable"}
THINKING_BUDGETS = {"minimal": 512, "low": 1024, "medium": 8192, "high": 24576, "xhigh": 32768, "max": 32768}


def thinking_config(model_id: str, effort: str | None) -> dict | None:
    """Gemini 3 takes a thinking level; Gemini 2.5 takes a token budget."""
    value = str(effort or "").strip().lower()
    if not value:
        return None
    model = (model_id or "").lower()
    if "gemini-3" in model:
        level = "low" if value in OFF_EFFORTS | {"minimal", "low"} else "high"
        return {"thinkingLevel": level}
    if "gemini-2.5" in model:
        if value in OFF_EFFORTS:
            return None if "pro" in model else {"thinkingBudget": 0}  # Pro cannot turn thinking off
        return {"thinkingBudget": THINKING_BUDGETS.get(value, 8192)}
    return None


class GoogleProvider(BaseProvider):
    name = "google"
    capabilities = ProviderCapabilities(
        streaming=True,
        native_tools=True,
        vision=True,
        json_mode=True,
        system_message=True,
        max_context=1000000,
        tool_calling_quality=0.85,
        reasoning_quality=0.8,
        speed_score=0.9,
    )

    def __init__(self):
        super().__init__()
        self.api_key = os.getenv("GOOGLE_API_KEY", "")
        self.base_url = "https://generativelanguage.googleapis.com/v1beta"

    def is_available(self) -> bool:
        return bool(self.api_key)

    def _build_contents(self, messages: list[Message], system: str | None):
        contents = []
        if system:
            contents.append({"role": "user", "parts": [{"text": f"[System]: {system}"}]})
            contents.append({"role": "model", "parts": [{"text": "Understood."}]})
        for m in messages:
            if m.role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{
                        "functionResponse": {
                            "name": m.name or "tool",
                            "response": {"result": m.content},
                        }
                    }],
                })
            elif m.role == "assistant":
                parts = [{"text": m.content}] if m.content else []
                for call in m.tool_calls or []:
                    fn = call.get("function", {})
                    arguments = fn.get("arguments", "{}")
                    part = {"functionCall": {
                        "name": fn.get("name") or call.get("name"),
                        "args": json.loads(arguments) if isinstance(arguments, str) else arguments,
                    }}
                    if call.get("thought_signature"):
                        part["thoughtSignature"] = call["thought_signature"]
                    parts.append(part)
                contents.append({"role": "model", "parts": parts or [{"text": ""}]})
            else:
                contents.append({"role": "user", "parts": attachments.to_google_parts(m.content)})
        return contents

    def _to_tools(self, tools: list[dict] | None) -> list[dict] | None:
        if not tools:
            return None
        decls = []
        for t in tools:
            fn = t.get("function", t)
            decls.append({
                "name": fn["name"],
                "description": fn.get("description", ""),
                "parametersJsonSchema": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        return [{"functionDeclarations": decls}]

    async def complete(
        self,
        messages,
        model_id,
        system=None,
        max_tokens=2048,
        stream=False,
        tools=None,
        temperature=None,
        tool_choice=None,
        reasoning_effort=None,
        **_ignored,
    ) -> ProviderResponse:
        body: dict = {
            "contents": self._build_contents(messages, None),
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        gtools = self._to_tools(tools)
        if gtools:
            body["tools"] = gtools
            if tool_choice == "required":
                body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        if temperature is not None:
            body["generationConfig"]["temperature"] = temperature
        thinking = thinking_config(model_id, reasoning_effort)
        if thinking:
            body["generationConfig"]["thinkingConfig"] = thinking

        url = f"{self.base_url}/models/{model_id}:generateContent"
        headers = {"x-goog-api-key": self.api_key}
        try:
            async with provider_client(self.name, self.base_url, headers) as client:
                r = await client.post(url, json=body, headers=headers)
                r.raise_for_status()
                data = r.json()
            text = ""
            tool_calls = []
            for cand in data.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    if "text" in part and not part.get("thought"):
                        text += part["text"]
                    elif "functionCall" in part:
                        fc = part["functionCall"]
                        tool_calls.append({
                            "id": fc.get("name", "fc"),
                            "name": fc.get("name", ""),
                            "args": fc.get("args") or {},
                            "thought_signature": part.get("thoughtSignature"),
                        })
            usage = data.get("usageMetadata") or {}
            return ProviderResponse(
                content=text, model_id=model_id, provider=self.name, tool_calls=tool_calls,
                input_tokens=token_count(usage.get("promptTokenCount")) + token_count(usage.get("toolUsePromptTokenCount")),
                output_tokens=token_count(usage.get("candidatesTokenCount")) + token_count(usage.get("thoughtsTokenCount")),
                cache_read_tokens=token_count(usage.get("cachedContentTokenCount")),
                finish_reason=next((c.get("finishReason") for c in data.get("candidates", []) if c.get("finishReason")), None),
            )
        except Exception as e:
            return ProviderResponse(
                content="", model_id=model_id, provider=self.name, success=False, error=provider_error(e)
            )

    async def stream_complete(
        self,
        messages,
        model_id,
        system=None,
        max_tokens=2048,
        tools=None,
        temperature=None,
        tool_choice=None,
        reasoning_effort=None,
        **_ignored,
    ) -> AsyncIterator[dict]:
        body: dict = {
            "contents": self._build_contents(messages, None),
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        gtools = self._to_tools(tools)
        if gtools:
            body["tools"] = gtools
            if tool_choice == "required":
                body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        if temperature is not None:
            body["generationConfig"]["temperature"] = temperature
        thinking = thinking_config(model_id, reasoning_effort)
        if thinking:
            body["generationConfig"]["thinkingConfig"] = thinking

        url = (
            f"{self.base_url}/models/{model_id}:streamGenerateContent"
            "?alt=sse"
        )
        text = ""
        tool_calls = []
        usage = {}
        finish_reason = None
        headers = {"x-goog-api-key": self.api_key}
        try:
            async with provider_client(self.name, self.base_url, headers) as client:
                async with client.stream("POST", url, json=body, headers=headers) as resp:
                    if resp.is_error:
                        await resp.aread()
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            chunk = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        usage.update(chunk.get("usageMetadata") or {})
                        for cand in chunk.get("candidates", []):
                            finish_reason = cand.get("finishReason") or finish_reason
                            for part in cand.get("content", {}).get("parts", []):
                                if "text" in part and not part.get("thought"):
                                    tok = part["text"]
                                    text += tok
                                    yield {"type": "token", "text": tok}
                                elif "functionCall" in part:
                                    fc = part["functionCall"]
                                    tc = {
                                        "id": fc.get("name", "fc"),
                                        "name": fc.get("name", ""),
                                        "args": fc.get("args") or {},
                                        "thought_signature": part.get("thoughtSignature"),
                                    }
                                    tool_calls.append(tc)
                                    yield {
                                        "type": "tool_call_delta",
                                        "index": len(tool_calls) - 1,
                                        "id": tc["id"],
                                        "name": tc["name"],
                                        "arguments": json.dumps(tc["args"]),
                                    }
        except Exception as e:
            yield {
                "type": "done",
                "response": ProviderResponse(
                    content="", model_id=model_id, provider=self.name,
                    success=False, error=provider_error(e),
                    input_tokens=token_count(usage.get("promptTokenCount")) + token_count(usage.get("toolUsePromptTokenCount")),
                    output_tokens=token_count(usage.get("candidatesTokenCount")) + token_count(usage.get("thoughtsTokenCount")),
                ),
            }
            return

        yield {
            "type": "done",
            "response": ProviderResponse(
                content=text, model_id=model_id, provider=self.name, tool_calls=tool_calls,
                input_tokens=token_count(usage.get("promptTokenCount")) + token_count(usage.get("toolUsePromptTokenCount")),
                output_tokens=token_count(usage.get("candidatesTokenCount")) + token_count(usage.get("thoughtsTokenCount")),
                cache_read_tokens=token_count(usage.get("cachedContentTokenCount")),
                finish_reason=finish_reason,
            ),
        }
