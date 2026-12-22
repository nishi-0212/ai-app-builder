"""Shared implementation for OpenAI-compatible chat-completions APIs (Groq, OpenRouter)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

from app.services.llm.base_provider import (
    BaseProvider,
    CompletionRequest,
    CompletionResult,
    ErrorKind,
    ProviderError,
    StreamChunk,
    TokenUsage,
)


class OpenAICompatibleProvider(BaseProvider):
    max_tokens_field = "max_tokens"

    def _payload(self, request: CompletionRequest, model: str, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.messages],
            "temperature": request.temperature,
            self.max_tokens_field: request.max_output_tokens,
            "stream": stream,
        }
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _usage(data: dict[str, Any]) -> TokenUsage | None:
        usage = data.get("usage") or (data.get("x_groq") or {}).get("usage")
        if not isinstance(usage, dict):
            return None
        return TokenUsage(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"))

    def _check_body_error(self, data: dict[str, Any]) -> None:
        error = data.get("error")
        if error:
            message = error.get("message") if isinstance(error, dict) else str(error)
            code = error.get("code") if isinstance(error, dict) else None
            kind = ErrorKind.RATE_LIMITED if code == 429 else ErrorKind.SERVER
            raise ProviderError(self.name, kind, self._clean(str(message)))

    async def complete(self, request: CompletionRequest, model: str) -> CompletionResult:
        started = time.perf_counter()
        response = await self._request("POST", "chat/completions", json=self._payload(request, model, stream=False))
        data = self._json(response)
        self._check_body_error(data)
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(self.name, ErrorKind.INVALID_RESPONSE, "response contained no choices")
        message = choices[0].get("message") or {}
        text = message.get("content") or ""
        finish = choices[0].get("finish_reason")
        self._ensure_text(text, finish)
        return CompletionResult(
            provider=self.name,
            model=data.get("model") or model,
            text=text,
            finish_reason=finish,
            usage=self._usage(data) or TokenUsage(),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def stream(self, request: CompletionRequest, model: str) -> AsyncIterator[StreamChunk]:
        usage: TokenUsage | None = None
        finish: str | None = None
        async for data in self._sse_json("chat/completions", self._payload(request, model, stream=True)):
            self._check_body_error(data)
            usage = self._usage(data) or usage
            for choice in data.get("choices") or []:
                delta = (choice.get("delta") or {}).get("content")
                finish = choice.get("finish_reason") or finish
                if delta:
                    yield StreamChunk(text=delta)
        yield StreamChunk(finish_reason=finish, usage=usage or TokenUsage())
