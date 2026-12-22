from __future__ import annotations

import shutil
from datetime import UTC

import pytest
from pydantic import ValidationError

from app.core.config import BACKEND_DIR, Settings
from app.models import User
from app.utils import system_checks


def test_env_example_parses(tmp_path):
    env = tmp_path / ".env"
    shutil.copy(BACKEND_DIR / ".env.example", env)
    s = Settings(_env_file=env, data_dir=tmp_path)
    assert s.ai_provider_priority == ["gemini", "groq", "nvidia", "together", "ollama", "localai", "openrouter"]
    assert s.ai_provider_daily_request_budget == {"gemini": 200, "groq": 500, "nvidia": 200, "together": 100,
                                                  "openrouter": 40, "ollama": 0, "localai": 0}
    assert s.ai_preferred_model_patterns == ["*llama-4*", "*llama4*"]
    assert s.allow_local_ai_settings is None and s.local_ai_settings_editable
    assert s.gemini_api_key is None and s.jwt_secret_key is None  # empty values mean "not configured"
    assert s.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert s.secret_values() == []


def test_priority_validation(tmp_path):
    assert Settings(_env_file=None, ai_provider_priority="Groq, ollama").ai_provider_priority == ["groq", "ollama"]
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ai_provider_priority="groq,chatgpt")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ai_provider_priority="groq,groq")


def test_secrets_hidden_from_repr():
    s = Settings(_env_file=None, groq_api_key="gsk_" + "z" * 40)
    assert "zzzz" not in repr(s)
    assert s.secret_values() == ["gsk_" + "z" * 40]


def test_timestamps_are_timezone_aware(db):
    with db.session() as session:
        session.add(User(email="tz@example.com", password_hash="x"))
    with db.session() as session:
        user = session.query(User).one()
        assert user.created_at.tzinfo == UTC


def test_failed_tool_reports_stderr(monkeypatch):
    class Proc:
        returncode, stdout, stderr = 1, "\n", "failed to connect to the docker API"

    monkeypatch.setattr(system_checks.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(system_checks.subprocess, "run", lambda *a, **k: Proc())
    assert system_checks._run(["docker", "info"], 1) == (False, "failed to connect to the docker API")
