"""OpenRouter Provider — multi-model gateway (OpenAI-compatible)"""

from __future__ import annotations
import os
from typing import AsyncIterator
from .base import BaseProvider, Message, ProviderResponse, ProviderCapabilities
from .openai_compat import openai_complete, openai_stream

class OpenRouterProvider(BaseProvider):
    name = "openrouter"
    capabilities = ProviderCapabilities(
        streaming=True, native_tools=True, vision=True, json_mode=True,
        system_message=True, max_context=200000,
        tool_calling_quality=0.85, reasoning_quality=0.9, speed_score=0.7,
    )
    def __init__(self):
        super().__init__()
        self.api_key = os.getenv("OPENROUTER_API_KEY", "")
        self.base_url = "https://openrouter.ai/api/v1"
    def is_available(self) -> bool:
        return bool(self.api_key)
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://asrar.local",
            "X-Title": "Asrar Agent",
        }
    async def complete(self, messages, model_id, system=None, max_tokens=2048, stream=False, tools=None, temperature=None, tool_choice=None, reasoning_effort=None, **_ignored) -> ProviderResponse:
        return await openai_complete(
            base_url=self.base_url, headers=self.headers(), model_id=model_id,
            messages=messages, system=system, max_tokens=max_tokens, tools=tools,
            temperature=temperature, provider_name=self.name, tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
        )
    async def stream_complete(self, messages, model_id, system=None, max_tokens=2048, tools=None, temperature=None, tool_choice=None, reasoning_effort=None, **_ignored) -> AsyncIterator[dict]:
        async for ev in openai_stream(
            base_url=self.base_url, headers=self.headers(), model_id=model_id,
            messages=messages, system=system, max_tokens=max_tokens, tools=tools,
            temperature=temperature, provider_name=self.name, tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
        ):
            yield ev
