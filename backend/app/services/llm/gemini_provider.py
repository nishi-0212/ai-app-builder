"""Google Gemini (Generative Language API, v1beta REST).

The API key is sent in the ``x-goog-api-key`` header, never in the URL, so it
cannot end up in access logs or exception messages.

Free usage: only models matching ``GEMINI_ALLOWED_MODEL_PATTERNS`` are offered
(default: the Flash family, which has a free tier). Whether a request is billed
depends on the Google Cloud project behind the key; use a key from a project
WITHOUT billing enabled to guarantee free-tier-only usage.
"""

from __future__ import annotations

import fnmatch
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.services.llm.base_provider import (
    BaseProvider,
    CompletionRequest,
    CompletionResult,
    ErrorKind,
    ModelInfo,
    ProviderError,
    StreamChunk,
    TokenUsage,
)

_EXCLUDED_FRAGMENTS = ("embedding", "tts", "image", "audio", "live", "native", "aqa", "veo", "imagen")


class GeminiProvider(BaseProvider):
    name = "gemini"
    display_name = "Google Gemini"
    cost_note = "Free tier when the API key's Google Cloud project has no billing account attached."

    @property
    def enabled(self) -> bool:
        return self.settings.gemini_enabled

    @property
    def base_url(self) -> str:
        return self.settings.gemini_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return self.settings.gemini_api_key is not None

    def configured_default_model(self) -> str:
        return self.settings.gemini_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.gemini_api_key
        return {"x-goog-api-key": key.get_secret_value()} if key else {}

    def _secrets(self) -> list[str]:
        key = self.settings.gemini_api_key
        return [key.get_secret_value()] if key else []

    # -- errors --------------------------------------------------------------------
    def _raise_for_response(self, response: httpx.Response) -> None:
        # Gemini reports a bad key as 400 INVALID_ARGUMENT (reason API_KEY_INVALID), not 401.
        if response.status_code == 400 and (
            "API_KEY_INVALID" in response.text or "API key not valid" in response.text
        ):
            raise ProviderError(self.name, ErrorKind.AUTH, "API key not valid", status_code=400)
        try:
            super()._raise_for_response(response)
        except ProviderError as error:
            detail = _quota_detail(response.text) if response.status_code == 429 else ""
            if detail:
                error.message = f"{error.message.split(' For more information')[0]} {detail}"
                error.args = (error.message,)
            raise

    @staticmethod
    def _retry_after(response: httpx.Response, body: str) -> float | None:
        header = BaseProvider._retry_after(response, body)
        if header is not None:
            return header
        match = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body)
        return float(match.group(1)) if match else None

    # -- models --------------------------------------------------------------------
    def _allowed(self, model_id: str) -> bool:
        if any(fragment in model_id for fragment in _EXCLUDED_FRAGMENTS):
            return False
        return any(fnmatch.fnmatch(model_id, p) for p in self.settings.gemini_allowed_model_patterns)

    async def list_models(self) -> list[ModelInfo]:
        models: list[ModelInfo] = []
        page_token: str | None = None
        for _ in range(10):  # hard page cap
            params: dict[str, Any] = {"pageSize": 1000}
            if page_token:
                params["pageToken"] = page_token
            data = self._json(await self._request("GET", "models", params=params, timeout=self.settings.ai_health_timeout_seconds))
            for item in data.get("models", []):
                model_id = str(item.get("name", "")).removeprefix("models/")
                if "generateContent" not in item.get("supportedGenerationMethods", []):
                    continue
                if not model_id or not self._allowed(model_id):
                    continue
                models.append(
                    ModelInfo(
                        id=model_id,
                        provider=self.name,
                        display_name=item.get("displayName"),
                        context_window=item.get("inputTokenLimit"),
                        is_free=True,
                    )
                )
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return models

    # -- generation ------------------------------------------------------------------
    def _payload(self, request: CompletionRequest) -> dict[str, Any]:
        system_parts = [{"text": m.content} for m in request.messages if m.role == "system"]
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
            if m.role != "system"
        ]
        generation_config: dict[str, Any] = {
            "temperature": request.temperature,
            "maxOutputTokens": request.max_output_tokens,
        }
        if request.json_mode:
            generation_config["responseMimeType"] = "application/json"
        payload: dict[str, Any] = {"contents": contents, "generationConfig": generation_config}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        return payload

    @staticmethod
    def _usage(data: dict[str, Any]) -> TokenUsage | None:
        meta = data.get("usageMetadata")
        if not isinstance(meta, dict):
            return None
        # Thinking models may omit candidatesTokenCount; thoughts are billed as output.
        answer, thoughts = meta.get("candidatesTokenCount"), meta.get("thoughtsTokenCount")
        output = None if answer is None and thoughts is None else (answer or 0) + (thoughts or 0)
        return TokenUsage(input_tokens=meta.get("promptTokenCount"), output_tokens=output)

    def _parse_candidate(self, data: dict[str, Any], *, final: bool) -> tuple[str, str | None]:
        candidates = data.get("candidates") or []
        if not candidates:
            feedback = data.get("promptFeedback") or {}
            if feedback.get("blockReason"):
                raise ProviderError(
                    self.name, ErrorKind.BAD_REQUEST, f"prompt blocked by provider: {feedback['blockReason']}"
                )
            if final:
                raise ProviderError(self.name, ErrorKind.INVALID_RESPONSE, "response contained no candidates")
            return "", None
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        return text, candidate.get("finishReason")

    async def complete(self, request: CompletionRequest, model: str) -> CompletionResult:
        started = time.perf_counter()
        response = await self._request("POST", f"models/{model}:generateContent", json=self._payload(request))
        data = self._json(response)
        text, finish = self._parse_candidate(data, final=True)
        self._ensure_text(text, finish)
        return CompletionResult(
            provider=self.name,
            model=model,
            text=text,
            finish_reason=finish,
            usage=self._usage(data) or TokenUsage(),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def stream(self, request: CompletionRequest, model: str) -> AsyncIterator[StreamChunk]:
        usage: TokenUsage | None = None
        finish: str | None = None
        async for data in self._sse_json(f"models/{model}:streamGenerateContent?alt=sse", self._payload(request)):
            if "error" in data:
                raise ProviderError(self.name, ErrorKind.SERVER, self._clean(json.dumps(data["error"])))
            text, chunk_finish = self._parse_candidate(data, final=False)
            usage = self._usage(data) or usage
            finish = chunk_finish or finish
            if text:
                yield StreamChunk(text=text)
        yield StreamChunk(finish_reason=finish, usage=usage or TokenUsage())


def _quota_detail(body: str) -> str:
    """Gemini says only "You exceeded your current quota"; its details say which limit, so the reason is clear
    (e.g. "daily free limit: 20 requests per day for this model; it resets in about 20 h")."""
    try:
        details = json.loads(body).get("error", {}).get("details", [])
    except (ValueError, AttributeError):
        return ""
    limit_text, wait = "", None
    for item in details if isinstance(details, list) else []:
        for violation in item.get("violations", []) or []:
            quota_id = str(violation.get("quotaId", ""))
            value = violation.get("quotaValue")
            per = "per day" if "PerDay" in quota_id else "per minute" if "PerMinute" in quota_id else ""
            what = "tokens" if "Token" in quota_id else "requests"
            if per and value is not None:
                limit_text = f"({'daily' if per == 'per day' else 'per-minute'} free limit: {value} {what} {per} for this model"
        match = re.match(r"(\d+(?:\.\d+)?)s$", str(item.get("retryDelay", "")))
        if match:
            wait = float(match.group(1))
    if not limit_text:
        return ""
    if wait:
        limit_text += f"; it resets in about {wait / 3600:.0f} h" if wait >= 5400 else f"; try again in {wait:.0f} s"
    return limit_text + ")"

