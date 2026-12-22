"""Groq (OpenAI-compatible API). The free plan covers every model it lists,
subject to per-model rate limits; non-chat models (speech, guard) are excluded."""

from __future__ import annotations

from app.services.llm.base_provider import ModelInfo
from app.services.llm.openai_compatible import OpenAICompatibleProvider

_EXCLUDED_FRAGMENTS = ("whisper", "tts", "playai", "guard", "orpheus")


class GroqProvider(OpenAICompatibleProvider):
    name = "groq"
    display_name = "Groq"
    cost_note = "Free plan with per-model request/token rate limits."
    max_tokens_field = "max_completion_tokens"

    @property
    def enabled(self) -> bool:
        return self.settings.groq_enabled

    @property
    def base_url(self) -> str:
        return self.settings.groq_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return self.settings.groq_api_key is not None

    def configured_default_model(self) -> str:
        return self.settings.groq_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.groq_api_key
        return {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}

    def _secrets(self) -> list[str]:
        key = self.settings.groq_api_key
        return [key.get_secret_value()] if key else []

    async def list_models(self) -> list[ModelInfo]:
        data = self._json(await self._request("GET", "models", timeout=self.settings.ai_health_timeout_seconds))
        models = []
        for item in data.get("data", []):
            model_id = str(item.get("id", ""))
            if not model_id or item.get("active") is False:
                continue
            if any(fragment in model_id.lower() for fragment in _EXCLUDED_FRAGMENTS):
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    provider=self.name,
                    display_name=model_id,
                    context_window=item.get("context_window"),
                    is_free=True,
                )
            )
        return models
