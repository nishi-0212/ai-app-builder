"""LIVE integration tests against real AI providers (NOT mocked).

Run with:   .venv\\Scripts\\python -m pytest -m integration -v

Each provider test is skipped unless that provider is configured in
backend/.env (API key) or, for Ollama, reachable with at least one model pulled.
Every test sends at most one or two tiny prompts to stay within free quotas.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.database.connection import Database
from app.database.migrate import upgrade_to_head
from app.main import create_app
from app.services.llm.base_provider import ChatMessage, CompletionRequest
from app.services.llm.provider_manager import AIContext, build_provider_manager
from app.services.llm.usage_tracker import UsageTracker

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

PROMPT = CompletionRequest(
    messages=[ChatMessage(role="user", content="Reply with exactly the word: pong")],
    max_output_tokens=256,
    temperature=0.0,
)


def live_settings(tmp_path: Path) -> Settings:
    base = Settings()  # reads backend/.env and environment
    return base.model_copy(update={"data_dir": tmp_path / "data", "workspaces_dir": tmp_path / "ws",
                                   "environment": "test", "ai_allow_fallback": False})


def _ollama_ready(settings: Settings) -> bool:
    try:
        data = httpx.get(settings.ollama_base_url.rstrip("/") + "/api/tags", timeout=3).json()
        return bool(data.get("models"))
    except Exception:
        return False


def provider_or_skip(settings: Settings, name: str) -> None:
    if name == "ollama":
        if not settings.ollama_enabled or not _ollama_ready(settings):
            pytest.skip("Ollama not running or no model pulled")
        return
    if getattr(settings, f"{name}_api_key") is None:
        pytest.skip(f"{name.upper()}_API_KEY not configured")


@pytest.fixture
def live(tmp_path):
    settings = live_settings(tmp_path)
    upgrade_to_head(settings.resolved_database_url)
    db = Database(settings.resolved_database_url)
    manager = build_provider_manager(settings, UsageTracker(db))
    yield settings, manager
    db.dispose()


@pytest.mark.parametrize("name", ["gemini", "groq", "ollama", "openrouter"])
async def test_live_provider_models_and_completion(live, name):
    settings, manager = live
    provider_or_skip(settings, name)
    health = await manager.providers[name].check_health()
    assert health.reachable and health.error is None, health.error

    models = await manager.registry.get_models(name, refresh=True)
    assert models, f"{name} returned no free models"
    assert all(m.is_free for m in models)

    result = await manager.complete(PROMPT, AIContext(provider=name, allow_fallback=False, purpose="integration"))
    print(f"\n[LIVE] {name}/{result.model}: {result.text!r} tokens={result.usage} {result.latency_ms}ms")
    assert result.provider == name
    assert "pong" in result.text.lower()
    await manager.aclose()


@pytest.mark.parametrize("name", ["gemini", "groq", "ollama", "openrouter"])
async def test_live_streaming(live, name):
    settings, manager = live
    provider_or_skip(settings, name)
    events = [e async for e in manager.stream(PROMPT, AIContext(provider=name, allow_fallback=False))]
    assert events[-1]["type"] == "end", events[-1]
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    print(f"\n[LIVE stream] {name}: {text!r} usage={events[-1]['usage']}")
    assert "pong" in text.lower()
    await manager.aclose()


class Answer(BaseModel):
    language: str
    year: int


async def test_live_structured_json(live):
    settings, manager = live
    available = [n for n in manager.priority if (n != "ollama" and getattr(settings, f"{n}_api_key") is not None)
                 or (n == "ollama" and _ollama_ready(settings))]
    if not available:
        pytest.skip("no live provider configured")
    request = CompletionRequest(
        messages=[ChatMessage(role="user", content="In which year was the Python programming language first released? "
                                                    "language must be 'Python'.")],
        max_output_tokens=512,
        temperature=0.0,
    )
    out = await manager.complete_json(request, Answer, AIContext(provider=available[0], allow_fallback=False))
    print(f"\n[LIVE json] {out.result.provider}/{out.result.model}: {out.data} attempts={out.attempts}")
    assert out.data.language.lower() == "python"
    assert out.data.year == 1991
    await manager.aclose()


def test_live_api_flow(tmp_path):
    """Register -> status -> models -> real completion through the HTTP API."""
    settings = live_settings(tmp_path).model_copy(update={"ai_allow_fallback": True})
    with TestClient(create_app(settings)) as client:
        status = client.get("/api/ai/status?refresh=true").json()
        if not status["any_available"]:
            pytest.skip("no AI provider available: " + str({p["name"]: p["error"] for p in status["providers"]}))
        client.post("/api/users/register", json={"email": "live@example.com", "password": "l1ve-test-pass"})
        token = client.post("/api/users/login", json={"email": "live@example.com", "password": "l1ve-test-pass"}).json()
        headers = {"Authorization": f"Bearer {token['access_token']}"}
        response = client.post("/api/ai/test", headers=headers,
                               json={"prompt": "Reply with exactly the word: pong", "max_output_tokens": 256})
        assert response.status_code == 200, response.text
        body = response.json()
        print(f"\n[LIVE api] {body['provider']}/{body['model']}: {body['text']!r}")
        assert "pong" in body["text"].lower()
        assert client.get("/api/users/usage", headers=headers).json()["total_requests"] >= 1
