"""Together AI (optional, OpenAI-compatible). Only Together's own free models are offered: the name ends in "-Free"
AND every listed price is zero. A zero price alone is not enough: Together lists many models at zero that have no
pay-per-request price at all (they run only on rented, dedicated servers), and those are never used. A "payment required" answer (402) is reported as an exhausted
free quota; the request then moves to the next free service, never to a paid model."""

from __future__ import annotations

from typing import Any

import httpx

from app.services.llm.base_provider import ErrorKind, ModelInfo, ProviderError
from app.services.llm.openai_compatible import OpenAICompatibleProvider
from app.services.llm.openrouter_provider import is_free_pricing

_CHAT_TYPES = {"chat", "language", "code"}


class TogetherProvider(OpenAICompatibleProvider):
    name = "together"
    display_name = "Together AI"
    cost_note = "Only zero-priced models are listed and used."
    rate_limits_per_model = False  # free use is limited per account

    @property
    def enabled(self) -> bool:
        return self.settings.together_enabled

    @property
    def base_url(self) -> str:
        return self.settings.together_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return self.settings.together_api_key is not None

    def configured_default_model(self) -> str:
        return self.settings.together_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.together_api_key
        return {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}

    def _secrets(self) -> list[str]:
        key = self.settings.together_api_key
        return [key.get_secret_value()] if key else []

    def _raise_for_response(self, response: httpx.Response) -> None:
        if response.status_code == 402:
            raise ProviderError(self.name, ErrorKind.QUOTA_EXHAUSTED,
                                "Together AI asks for credits for this request (402); it is not used", status_code=402)
        super()._raise_for_response(response)

    async def list_models(self) -> list[ModelInfo]:
        response = await self._request("GET", "models", timeout=self.settings.ai_health_timeout_seconds)
        try:
            data: Any = response.json()  # a bare list (older answers: {"data": [...]})
        except ValueError as exc:
            raise ProviderError(self.name, ErrorKind.INVALID_RESPONSE, "response was not valid JSON") from exc
        items = data.get("data", []) if isinstance(data, dict) else data if isinstance(data, list) else []
        models = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id", ""))
            kind = str(item.get("type") or "chat").lower()
            if (not model_id or kind not in _CHAT_TYPES or not model_id.lower().endswith("-free")
                    or not is_free_pricing(item.get("pricing"))):
                continue
            models.append(ModelInfo(id=model_id, provider=self.name, display_name=item.get("display_name") or model_id,
                                    context_window=item.get("context_length"), is_free=True))
        return models
