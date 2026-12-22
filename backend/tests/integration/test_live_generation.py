"""LIVE end-to-end generation with real AI providers (NOT mocked).

Run with:   .venv\\Scripts\\python -m pytest -m integration -k live_generation -v -s

Spends roughly 10-20 AI requests (one per stage and per file, plus corrections).
Uses an isolated temporary database and workspace. Skipped if no provider is configured.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.conftest import register_and_login

pytestmark = pytest.mark.integration

PROMPT = (
    "Create a small Python command-line to-do list manager. Commands: add a task with a title, list tasks, "
    "mark a task done by id, delete a task by id. Store tasks in a JSON file. Include pytest tests for the "
    "storage logic. No web server and no third-party packages except pytest."
)


def test_live_generation_of_a_small_app(tmp_path: Path) -> None:
    base = Settings()
    if not any(getattr(base, f"{p}_api_key") for p in ("gemini", "groq", "openrouter")):
        pytest.skip("No external AI provider configured")
    settings = base.model_copy(update={
        "data_dir": tmp_path / "data", "workspaces_dir": tmp_path / "ws", "environment": "test",
        "ai_allow_fallback": True, "max_generations_per_day": 5,
    })
    with TestClient(create_app(settings)) as client:
        headers = register_and_login(client, email="live@example.com")
        started = client.post("/api/projects/generate", json={"prompt": PROMPT, "clarification_mode": "assume"},
                              headers=headers)
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        deadline = time.monotonic() + 1800
        seen = 0
        while time.monotonic() < deadline:
            job = client.get(f"/api/jobs/{job_id}", headers=headers).json()
            for event in client.get(f"/api/jobs/{job_id}/logs", params={"after": seen}, headers=headers).json():
                seen = event["id"]
                print(f"[{event['level']}] {event['message']}")
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(2)
        project_id = started.json()["project"]["id"]
        gen = client.get(f"/api/projects/{project_id}/generation", headers=headers).json()
        print("status:", gen["status"], "| validation:", (gen["validation"] or {}).get("status"),
              "| AI requests:", gen["ai_requests"], "| corrections:", gen["correction_attempts"])
        for issue in (gen["validation"] or {}).get("issues", []):
            print(f"  {issue['severity']}: {issue['file']}:{issue['line']} {issue['message']}")
        assert job["status"] == "succeeded", job
        assert gen["status"] == "succeeded", gen["error"]
        files = client.get(f"/api/projects/{project_id}/files", headers=headers).json()
        assert any(f["path"].endswith(".py") for f in files)
