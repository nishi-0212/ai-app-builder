"""Another AI on this computer, served through an OpenAI-compatible API: LM Studio (default address
http://localhost:1234/v1), llama.cpp's server, Jan, vLLM, LocalAI... No data leaves the machine, so, like Ollama, it
may be used for local-only (private) work."""

from __future__ import annotations

from app.services.llm.base_provider import ModelInfo
from app.services.llm.openai_compatible import OpenAICompatibleProvider


class LocalAIProvider(OpenAICompatibleProvider):
    name = "localai"
    display_name = "Other AI on this computer"
    is_local = True
    cost_note = "Runs on this machine; free."

    @property
    def enabled(self) -> bool:
        return self.settings.localai_enabled

    @property
    def base_url(self) -> str:
        return self.settings.localai_base_url.rstrip("/") + "/"

    def is_configured(self) -> bool:
        return bool(self.settings.localai_base_url)

    def configured_default_model(self) -> str:
        return self.settings.localai_default_model

    def _headers(self) -> dict[str, str]:
        key = self.settings.localai_api_key
        return {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}

    def _secrets(self) -> list[str]:
        key = self.settings.localai_api_key
        return [key.get_secret_value()] if key else []

    async def list_models(self) -> list[ModelInfo]:
        data = self._json(await self._request("GET", "models", timeout=self.settings.ai_health_timeout_seconds))
        models = []
        for item in data.get("data", []) if isinstance(data, dict) else []:
            model_id = str(item.get("id", "")) if isinstance(item, dict) else ""
            if not model_id or "embed" in model_id.lower():
                continue
            models.append(ModelInfo(id=model_id, provider=self.name, display_name=model_id, is_free=True, is_local=True))
        return models
