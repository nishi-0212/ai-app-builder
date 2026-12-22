from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.services.llm.base_provider import ModelInfo, TokenUsage


class ProviderInfoOut(BaseModel):
    name: str
    display_name: str
    is_local: bool
    enabled: bool
    configured: bool
    priority: int | None
    default_model: str | None
    cost_note: str
    daily_request_budget: int | None


class ProviderStatusOut(ProviderInfoOut):
    reachable: bool
    available: bool
    latency_ms: int | None
    error: str | None
    error_kind: str | None
    details: dict[str, Any]
    checked_at: datetime
    cooldown_seconds: float
    cooldown_reason: str | None
    models_cooling_down: dict[str, float] = {}
    requests_today: int | None
    budget_exhausted: bool


class AIStatusOut(BaseModel):
    any_available: bool
    local_available: bool
    preferred_order: list[str]
    allow_fallback: bool
    providers: list[ProviderStatusOut]


class ProviderModelsOut(BaseModel):
    provider: str
    default_model: str | None
    error: str | None
    models: list[ModelInfo]


class ModelsOut(BaseModel):
    providers: list[ProviderModelsOut]


class ModelSelectIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=255)
    allow_external_providers: bool | None = Field(
        default=None, description="Set False to restrict all of your AI work to local providers."
    )


class SelectionIn(BaseModel):
    """provider and model both empty = automatic (the configured order of free providers)."""
    provider: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=255)
    allow_external_providers: bool = True


class SelectionOut(BaseModel):
    provider: str | None
    model: str | None
    allow_external_providers: bool
    updated_at: datetime | None = None


class AITestIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    system: str | None = Field(default=None, max_length=4000)
    provider: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=255)
    json_mode: bool = False
    local_only: bool = False
    max_output_tokens: int = Field(default=512, ge=1, le=2048)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)


class AITestOut(BaseModel):
    provider: str
    model: str
    text: str
    finish_reason: str | None
    usage: TokenUsage
    latency_ms: int
    parsed_json: Any | None = None


class LocalAIOut(BaseModel):
    editable: bool = Field(description="Can the addresses be changed here (not on a hosted server)")
    reason: str | None
    ollama_url: str | None
    localai_url: str | None
    ollama_enabled: bool
    localai_enabled: bool


class LocalAIIn(BaseModel):
    ollama_url: str | None = Field(default=None, max_length=200, description="e.g. http://localhost:11434")
    localai_url: str | None = Field(default=None, max_length=200,
                                    description="OpenAI-compatible server, e.g. http://localhost:1234/v1 (LM Studio)")


class RelayAnswerIn(BaseModel):
    """What the user's browser got back from the AI on their computer."""

    text: str | None = Field(default=None, max_length=1_000_000)
    error: str | None = Field(default=None, max_length=2000)
    finish_reason: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=255)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
