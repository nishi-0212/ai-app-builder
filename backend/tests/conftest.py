from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.connection import Database
from app.database.migrate import upgrade_to_head
from app.main import create_app
from app.services.llm.provider_manager import PROVIDER_CLASSES, ProviderManager
from app.services.llm.usage_tracker import UsageTracker
from tests.fakes import FakeAI

FAKE_GEMINI_KEY = "AIzaFAKE" + "g" * 31
FAKE_GROQ_KEY = "gsk_" + "q" * 40
FAKE_OPENROUTER_KEY = "sk-or-v1-" + "r" * 40


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        data_dir=tmp_path / "data",
        workspaces_dir=tmp_path / "workspaces",
        jwt_secret_key="test-jwt-secret-" + "x" * 40,
        gemini_api_key=FAKE_GEMINI_KEY,
        groq_api_key=FAKE_GROQ_KEY,
        openrouter_api_key=FAKE_OPENROUTER_KEY,
        ollama_enabled=True,
        localai_enabled=False,  # tests that need it switch it on with a 127.0.0.1 address
        together_enabled=True,  # no key: "not set up" unless a test gives one
        together_paid_models="",  # free models only, unless a test allows a paid one
        gemini_default_model="",
        groq_default_model="",
        ollama_default_model="",
        openrouter_default_model="",
        ai_provider_priority="gemini,groq,ollama,openrouter",
        ai_backoff_base_seconds=0.001,
        ai_backoff_max_seconds=0.01,
        ai_max_retries=2,
        auth_rate_limit_per_minute=1000,
        # Unit tests never depend on a Docker daemon (Docker runs are covered by integration tests).
        execution_backend="host",
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def db(settings: Settings) -> Iterator[Database]:
    upgrade_to_head(settings.resolved_database_url)
    database = Database(settings.resolved_database_url)
    yield database
    database.dispose()


@pytest.fixture
def fake_ai() -> FakeAI:
    return FakeAI()


class RecordingSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def build_manager(settings: Settings, db: Database | None, fake_ai: FakeAI) -> ProviderManager:
    transport = fake_ai.transport()
    providers = {name: cls(settings, transport=transport) for name, cls in PROVIDER_CLASSES.items()}
    return ProviderManager(settings, providers, UsageTracker(db) if db else None, sleep=RecordingSleep())


@pytest.fixture
def manager(settings: Settings, db: Database, fake_ai: FakeAI) -> ProviderManager:
    return build_manager(settings, db, fake_ai)


@pytest.fixture
def client(settings: Settings, fake_ai: FakeAI) -> Iterator[TestClient]:
    app = create_app(settings, ai_transport=fake_ai.transport())
    with TestClient(app) as test_client:
        yield test_client


def register_and_login(client: TestClient, email: str = "alice@example.com", password: str = "s3cure-passw0rd") -> dict[str, str]:
    response = client.post("/api/users/register", json={"email": email, "password": password})
    assert response.status_code == 201, response.text
    response = client.post("/api/users/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def auth_headers(client: TestClient) -> dict[str, str]:
    return register_and_login(client)
