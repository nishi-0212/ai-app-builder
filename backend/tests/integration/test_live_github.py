"""LIVE GitHub tests against real public repositories (network; NOT mocked).

Run with:   .venv\\Scripts\\python -m pytest -m integration -k live_github -v -s

Clones small public repositories into an isolated temporary workspace. The AI summary
is switched off here (it is exercised by the live generation test); only git and the
GitHub REST API are used: about 2 unauthenticated API calls per repository.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, register_and_login

pytestmark = pytest.mark.integration


@pytest.fixture
def live(tmp_path: Path) -> Iterator[tuple[TestClient, dict]]:
    settings = make_settings(tmp_path, github_ai_summary=False, max_projects_per_user=10)
    with TestClient(create_app(settings)) as client:
        yield client, register_and_login(client)


def connect(client: TestClient, headers: dict, **body) -> tuple[int, dict]:
    response = client.post("/api/github/connect", json={"ai_summary": False, **body}, headers=headers)
    assert response.status_code == 202, response.text
    out = response.json()
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{out['job_id']}", headers=headers).json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return out["project"]["id"], job
        time.sleep(0.5)
    raise AssertionError("connect job did not finish in 5 minutes")


def test_live_github_hello_world(live) -> None:
    client, headers = live
    pid, job = connect(client, headers, repository_url="https://github.com/octocat/Hello-World")
    assert job["status"] == "succeeded", job
    status = client.get(f"/api/github/{pid}/status", params={"check_remote": True}, headers=headers).json()
    assert status["repository"]["default_branch"] == "master"
    assert {"master", "test"} <= set(status["repository"]["branches"])
    assert status["working_tree"]["push_disabled"] is True
    assert status["remote"]["state"] == "up_to_date"


def test_live_github_python_library(live) -> None:
    client, headers = live
    pid, job = connect(client, headers, repository_url="https://github.com/pallets/itsdangerous")
    assert job["status"] == "succeeded", job
    analysis = client.get(f"/api/github/{pid}/summary", headers=headers).json()["analysis"]
    assert analysis["primary_language"] == "python"
    assert any(f["path"] == "pyproject.toml" for f in analysis["dependency_files"])
    assert any(c["path"].startswith("src/itsdangerous/") for c in analysis["core_files"])
    assert analysis["syntax_errors"] == []


def test_live_github_fullstack_template(live) -> None:
    client, headers = live
    pid, job = connect(client, headers, repository_url="https://github.com/fastapi/full-stack-fastapi-template")
    assert job["status"] == "succeeded", job
    analysis = client.get(f"/api/github/{pid}/summary", headers=headers).json()["analysis"]
    frameworks = {f["name"] for f in analysis["frameworks"]}
    assert {"FastAPI", "React", "SQLModel", "Vite"} <= frameworks
    assert any(r["path"].startswith("/items") for r in analysis["api_routes"])
    assert {"User", "Item"} <= {m["name"] for m in analysis["database_models"]}
    entries = {e["path"] for e in analysis["entry_points"]}
    assert {"backend/app/main.py", "frontend/src/main.tsx"} <= entries


def test_live_github_errors_are_explained(live) -> None:
    client, headers = live
    _, job = connect(client, headers, repository_url="https://github.com/octocat/this-repo-does-not-exist-12345")
    assert job["status"] == "failed" and "token" in job["error"]
    _, job = connect(client, headers, repository_url="https://github.com/octocat/Hello-World", branch="no-such-branch",
                     name="branch-check")
    assert job["status"] == "failed" and "Available branches" in job["error"]
