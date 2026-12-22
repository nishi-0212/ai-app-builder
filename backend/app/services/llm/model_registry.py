"""Discovers and caches each provider's *free* models, and resolves which model to use.

Resolution never invents a model: a requested model must appear in the
provider's discovered (free-filtered) list, which is what guarantees that a
paid model cannot be selected.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from collections.abc import Callable

from app.core.exceptions import ModelNotAvailableError
from app.services.llm.base_provider import BaseProvider, ModelInfo

_PENALISED = ("preview", "exp", "lite", "compound", "mini", "nano", "vision", "latest")


def rank_key(provider: str, model_id: str) -> tuple:
    """Heuristic ordering for picking a default model when none is configured.

    Prefers stable, non-'lite' models and larger parameter counts / newer
    versions. Users can always override via settings or explicit selection.
    """
    lowered = model_id.lower()
    penalty = sum(1 for word in _PENALISED if word in lowered)
    if provider == "ollama" and "coder" in lowered:
        penalty -= 1
    sizes = [float(s) for s in re.findall(r"(\d+(?:\.\d+)?)b(?![a-z])", lowered)]
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", lowered)]
    size = max(sizes) if sizes else 0.0
    version = numbers[0] if numbers else 0.0
    return (penalty, -size, -version, model_id)


def is_preferred(model_id: str, patterns: list[str] | tuple[str, ...]) -> bool:
    lowered = model_id.lower()
    return any(fnmatch.fnmatch(lowered, p.lower()) for p in patterns)


class ModelRegistry:
    def __init__(self, providers: dict[str, BaseProvider], ttl_seconds: int, clock: Callable[[], float] = time.monotonic,
                 preferred: list[str] | tuple[str, ...] = ()):
        self._providers = providers
        self._preferred = tuple(preferred)  # e.g. Llama 4: first wherever it is offered free
        self._ttl = ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, list[ModelInfo]]] = {}
        self._locks: dict[str, asyncio.Lock] = {name: asyncio.Lock() for name in providers}

    def invalidate(self, provider: str | None = None) -> None:
        if provider is None:
            self._cache.clear()
        else:
            self._cache.pop(provider, None)

    def cached(self, provider: str) -> list[ModelInfo] | None:
        entry = self._cache.get(provider)
        if entry and self._clock() - entry[0] < self._ttl:
            return entry[1]
        return None

    async def get_models(self, provider: str, *, refresh: bool = False) -> list[ModelInfo]:
        """Raises ProviderError if the provider cannot be queried."""
        if not refresh and (models := self.cached(provider)) is not None:
            return models
        async with self._locks[provider]:
            if not refresh and (models := self.cached(provider)) is not None:
                return models
            models = await self._providers[provider].list_models()
            models.sort(key=lambda m: (not m.is_free, not is_preferred(m.id, self._preferred), *rank_key(provider, m.id)))
            self._cache[provider] = (self._clock(), models)
            return models

    async def resolve_model(self, provider: str, requested: str | None = None) -> str:
        models = await self.get_models(provider)
        ids = [m.id for m in models]
        if requested:
            if requested in ids:
                return requested
            raise ModelNotAvailableError(
                f"Model '{requested}' is not available (free) on provider '{provider}'",
                details={"provider": provider, "model": requested},
            )
        configured = self._providers[provider].configured_default_model()
        if configured and configured in ids:
            return configured
        if not ids:
            raise ModelNotAvailableError(
                f"Provider '{provider}' has no usable free models", details={"provider": provider}
            )
        return ids[0]
