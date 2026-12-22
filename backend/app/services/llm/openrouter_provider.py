"""OpenRouter (optional). Only models whose listed price is zero for every
pricing component are offered, so a paid model can never be selected or used.
Free models have small daily request limits (see https://openrouter.ai/docs)."""

from __future__ import annotations

from typing import Any

import httpx

from app.services.llm.base_provider import ErrorKind, ModelInfo, ProviderError
from app.services.llm.openai_compatible import OpenAICompatibleProvider


def is_free_pricing(pricing: Any) -> bool:
    if not isinstance(pricing, dict) or not pricing:
        return False
    try:
        return all(float(value) == 0.0 for value in pricing.values() if value not in (None, ""))
    except (TypeError, ValueError):
        return False


class OpenRouterProvider(OpenAICompatibleProvider):
    name = "openrouter"
    display_name = "OpenRouter"
    cost_note = "Only zero-priced (':free') models are listed and used."
    rate_limits_per_model = False  # the free daily request limit is account-wide

    @property
    def enabled(self) -> bool:
        return self.settings.openrouter_enabled

    @property
    def base_url(self) -> str:
        return self.settings.openrouter_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return self.settings.openrouter_api_key is not None

    def configured_default_model(self) -> str:
        return self.settings.openrouter_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.openrouter_api_key
        headers = {"X-Title": self.settings.app_name, "HTTP-Referer": "http://localhost"}
        if key:
            headers["Authorization"] = f"Bearer {key.get_secret_value()}"
        return headers

    def _secrets(self) -> list[str]:
        key = self.settings.openrouter_api_key
        return [key.get_secret_value()] if key else []

    def _raise_for_response(self, response: httpx.Response) -> None:
        if response.status_code == 402:
            # Payment required: never fall through to anything billable.
            raise ProviderError(
                self.name, ErrorKind.QUOTA_EXHAUSTED, "OpenRouter requires credits for this request (402)", status_code=402
            )
        super()._raise_for_response(response)

    async def list_models(self) -> list[ModelInfo]:
        data = self._json(await self._request("GET", "models", timeout=self.settings.ai_health_timeout_seconds))
        models = []
        for item in data.get("data", []):
            model_id = str(item.get("id", ""))
            if not model_id or not is_free_pricing(item.get("pricing")):
                continue
            modalities = (item.get("architecture") or {}).get("output_modalities") or ["text"]
            if "text" not in modalities:
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    provider=self.name,
                    display_name=item.get("name"),
                    context_window=item.get("context_length"),
                    is_free=True,
                    supports_json="response_format" in (item.get("supported_parameters") or ["response_format"]),
                )
            )
        return models

    async def _health_probe(self) -> dict[str, Any]:
        # /key validates the API key and reports its limits without using quota.
        data = self._json(await self._request("GET", "key", timeout=self.settings.ai_health_timeout_seconds))
        info = data.get("data") or {}
        return {
            "is_free_tier": info.get("is_free_tier"),
            "limit": info.get("limit"),
            "usage": info.get("usage"),
        }
