"""NVIDIA API catalog (optional, OpenAI-compatible; https://build.nvidia.com). Hosted models are free for
development, with request-rate limits. The catalog's model list carries no prices and also contains embedding, image
and safety models, so only chat models matching ``NVIDIA_ALLOWED_MODEL_PATTERNS`` are offered (Llama 4 Scout and
Maverick among them). "Payment required" (402) is reported as an exhausted free quota; the request then moves to the
next free service, never to paid use."""

from __future__ import annotations

import fnmatch

import httpx

from app.services.llm.base_provider import ErrorKind, ModelInfo, ProviderError
from app.services.llm.openai_compatible import OpenAICompatibleProvider

_NOT_CHAT = ("embed", "rerank", "guard", "safety", "vision", "-vl", "reward", "parse", "clip", "nemoretriever")


class NvidiaProvider(OpenAICompatibleProvider):
    name = "nvidia"
    display_name = "NVIDIA"
    cost_note = "Free for development, with request-rate limits; only listed chat models are used."
    rate_limits_per_model = False  # the limit is per account

    @property
    def enabled(self) -> bool:
        return self.settings.nvidia_enabled

    @property
    def base_url(self) -> str:
        return self.settings.nvidia_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return self.settings.nvidia_api_key is not None

    def configured_default_model(self) -> str:
        return self.settings.nvidia_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.nvidia_api_key
        return {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}

    def _secrets(self) -> list[str]:
        key = self.settings.nvidia_api_key
        return [key.get_secret_value()] if key else []

    def _raise_for_response(self, response: httpx.Response) -> None:
        if response.status_code == 402:
            raise ProviderError(self.name, ErrorKind.QUOTA_EXHAUSTED,
                                "NVIDIA asks for payment for this request (402); it is not used", status_code=402)
        super()._raise_for_response(response)

    def _allowed(self, model_id: str) -> bool:
        lowered = model_id.lower()
        if any(word in lowered for word in _NOT_CHAT):
            return False
        return any(fnmatch.fnmatch(lowered, p.lower()) for p in self.settings.nvidia_allowed_model_patterns)

    async def list_models(self) -> list[ModelInfo]:
        data = self._json(await self._request("GET", "models", timeout=self.settings.ai_health_timeout_seconds))
        models = []
        for item in data.get("data", []):
            model_id = str(item.get("id", "")) if isinstance(item, dict) else ""
            if model_id and self._allowed(model_id):
                models.append(ModelInfo(id=model_id, provider=self.name, display_name=model_id, is_free=True))
        return models
