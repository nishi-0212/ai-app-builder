"""LIVE modification of a real cloned GitHub repository with real AI providers (NOT mocked).

Run with:   .venv\\Scripts\\python -m pytest -m integration -k live_modification -v -s

Clones expressjs/cors (small, public) into an isolated temporary workspace and database, asks
for a small change, then applies and reverts it locally. Spends roughly 5-15 AI requests.
Skipped if no external provider is configured. Nothing is ever pushed: the clone's push URL
is disabled, and the test checks that the commits stay local.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.conftest import register_and_login

pytestmark = pytest.mark.integration

PROMPT = "Throw a TypeError with a clear message when the maxAge option is a negative number"


def wait(client: TestClient, headers: dict, job_id: str, limit: float) -> dict:
    deadline, seen = time.monotonic() + limit, 0
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}", headers=headers).json()
        for event in client.get(f"/api/jobs/{job_id}/logs", params={"after": seen}, headers=headers).json():
            seen = event["id"]
            print(f"[{event['level']}] {event['message']}")
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(1)
    raise AssertionError(f"job {job_id} did not finish in {limit:.0f}s")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_live_modification_of_a_cloned_repository(tmp_path: Path) -> None:
    base = Settings()
    if not any(getattr(base, f"{p}_api_key") for p in ("gemini", "groq", "openrouter")):
        pytest.skip("No external AI provider configured")
    settings = base.model_copy(update={
        "data_dir": tmp_path / "data", "workspaces_dir": tmp_path / "ws", "environment": "test",
        "ai_allow_fallback": True, "github_ai_summary": False,
    })
    with TestClient(create_app(settings)) as client:
        headers = register_and_login(client, email="live-modify@example.com")
        connected = client.post("/api/github/connect", json={
            "repository_url": "https://github.com/expressjs/cors", "ai_summary": False}, headers=headers)
        assert connected.status_code == 202, connected.text
        pid = connected.json()["project"]["id"]
        assert wait(client, headers, connected.json()["job_id"], 300)["status"] == "succeeded"
        root = Path(client.get(f"/api/projects/{pid}", headers=headers).json()["path"])
        original = (root / "lib/index.js").read_bytes()
        base_commit = git(root, "rev-parse", "HEAD")

        started = client.post(f"/api/projects/{pid}/modify", json={"prompt": PROMPT}, headers=headers)
        assert started.status_code == 202, started.text
        mid = started.json()["modification"]["id"]
        job = wait(client, headers, started.json()["job_id"], 900)
        mod = client.get(f"/api/projects/{pid}/changes/{mid}", headers=headers).json()
        print("status:", mod["approval_status"], "| AI requests:", mod["ai_requests"],
              "| corrections:", mod["correction_attempts"], "| requires:", mod["requires"])
        for f in mod["files"]:
            print(f"--- {f['action']} {f['path']} (+{f['additions']} -{f['deletions']})\n{f['diff']}")
        assert job["status"] == "succeeded", job
        assert mod["approval_status"] == "pending"
        assert "lib/index.js" in [f["path"] for f in mod["files"]]
        assert (root / "lib/index.js").read_bytes() == original, "a proposal must not touch the files"

        approvals = {key: True for key in mod["requires"]}
        applied = client.post(f"/api/projects/{pid}/changes/apply", json={"modification_id": mid, **approvals},
                              headers=headers)
        assert applied.status_code == 200, applied.text
        out = applied.json()
        print("applied:", out["commit"], "| tests identified:", out["tests"]["identified"])
        assert "TypeError" in (root / "lib/index.js").read_text(encoding="utf-8")
        assert out["checkpoint_commit"] == base_commit and out["tests"]["executed"] is False
        assert "test/test.js" in out["tests"]["identified"]
        assert git(root, "status", "--porcelain") == ""
        assert git(root, "rev-list", "--count", "@{u}..HEAD") == "1"  # local only
        assert git(root, "remote", "get-url", "--push", "origin").startswith("no-push://")

        reverted = client.post(f"/api/projects/{pid}/changes/revert", json={"modification_id": mid}, headers=headers)
        assert reverted.status_code == 200, reverted.text
        assert (root / "lib/index.js").read_bytes() == original
        assert git(root, "diff", "--stat", base_commit, "HEAD") == ""
        history = client.get(f"/api/projects/{pid}/history", headers=headers).json()["commits"]
        assert [c.get("modification_id") for c in history[:2]] == [mid, mid]
