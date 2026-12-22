"""LIVE execution: real Docker containers, real package installs from PyPI/npm, real AI debugging (NOT mocked).

Run with:   .venv\\Scripts\\python -m pytest -m integration -k live_execution -v -s

* Docker tests are skipped when the Docker daemon is not running (start Docker Desktop first).
* Installs download packages from the internet (pytest, ruff; cors's npm devDependencies).
* The AI debugging test spends roughly 3-10 AI requests and is skipped without a configured provider.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.project import Project
from app.services.execution.docker_manager import DockerManager
from tests.conftest import register_and_login

pytestmark = pytest.mark.integration

PY_PROJECT = {
    "requirements.txt": "pytest>=8\n",
    "inventory.py": ("import sys\n\n\ndef total(items):\n    return sum(qty * price for qty, price in items)\n\n\n"
                     "if __name__ == '__main__':\n    print(total([(2, 1.5), (1, 3.0)]))\n"),
    "test_inventory.py": ("from inventory import total\n\n\ndef test_total():\n    assert total([(2, 1.5)]) == 3.0\n\n\n"
                          "def test_empty():\n    assert total([]) == 0\n"),
    "net_probe.py": ("import urllib.request\n\nif __name__ == '__main__':\n"
                     "    urllib.request.urlopen('https://pypi.org', timeout=5)\n    print('NETWORK REACHABLE')\n"),
}
BUGGY_NODE = {
    "package.json": json.dumps({"name": "pricing", "version": "1.0.0", "scripts": {"test": "node --test"}}),
    "lib/pricing.js": ("// Applies a percentage discount to a price.\nfunction applyDiscount(price, percent) {\n"
                       "  return price - percent\n}\n\nmodule.exports = { applyDiscount }\n"),
    "test/pricing.test.js": ("const test = require('node:test')\nconst assert = require('node:assert')\n"
                             "const { applyDiscount } = require('../lib/pricing')\n\n"
                             "test('applies a percentage discount', () => {\n"
                             "  assert.strictEqual(applyDiscount(200, 10), 180)\n  assert.strictEqual(applyDiscount(50, 50), 25)\n"
                             "})\n"),
}

docker_running = DockerManager(Settings()).status(refresh=True)["available"]
needs_docker = pytest.mark.skipif(not docker_running, reason="Docker daemon is not running")


class Live:
    def __init__(self, client: TestClient, headers: dict, app: Any):
        self.client, self.headers, self.app = client, headers, app

    def project(self, name: str, files: dict[str, str]) -> int:
        uid = self.client.get("/api/users/me", headers=self.headers).json()["id"]
        root = self.app.state.settings.generated_projects_dir / f"u{uid}" / name
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8", newline="\n")
        with self.app.state.db.session() as session:
            p = Project(user_id=uid, name=name, project_type="generated", status="ready", path=str(root.resolve()))
            session.add(p)
            session.flush()
            return p.id

    def wait(self, job_id: str, limit: float = 1200) -> dict:
        deadline, seen = time.monotonic() + limit, 0
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/jobs/{job_id}", headers=self.headers).json()
            for event in self.client.get(f"/api/jobs/{job_id}/logs", params={"after": seen}, headers=self.headers).json():
                seen = event["id"]
                print(f"  [{event['level']}] {event['message'][:300]}".encode("ascii", "replace").decode())
            if job["status"] in ("succeeded", "failed", "cancelled"):
                return job
            time.sleep(1)
        raise AssertionError(f"job {job_id} did not finish")

    def execute(self, pid: int, path: str, **body: Any) -> dict:
        r = self.client.post(f"/api/projects/{pid}/{path}", json={"allow_host_execution": True, **body},
                             headers=self.headers)
        assert r.status_code == 202, r.text
        self.wait(r.json()["job_id"])
        e = self.client.get(f"/api/projects/{pid}/executions/{r.json()['execution']['id']}", headers=self.headers).json()
        print(f"==> {path} {body}: {e['status']} exit={e['exit_code']} {e['duration_ms']} ms backend={e['backend']}")
        return e


def live(tmp_path: Path, **overrides: Any):
    settings = Settings().model_copy(update={"data_dir": tmp_path / "data", "workspaces_dir": tmp_path / "ws",
                                             "environment": "test", **overrides})
    app = create_app(settings)
    client = TestClient(app)
    client.__enter__()
    return Live(client, register_and_login(client, email="live-exec@example.com"), app)


def _install_test_lint(lv: Live, backend: str) -> None:
    pid = lv.project("inventory", PY_PROJECT)
    installed = lv.execute(pid, "install", approve=True)
    assert installed["status"] == "succeeded", installed["error"]
    assert installed["backend"] == backend
    tested = lv.execute(pid, "test")
    assert tested["status"] == "succeeded", tested["output"]
    assert tested["details"]["results"]["source"] == "junit-xml"
    assert tested["details"]["results"]["summary"]["passed"] == 2
    linted = lv.execute(pid, "test", kind="lint")
    assert linted["details"]["results"]["tool"] == "ruff", linted["output"]
    print("lint:", linted["details"]["results"])
    ran = lv.execute(pid, "run", command="python:inventory.py")
    assert ran["status"] == "succeeded" and ran["output"].strip() == "6.0"


@needs_docker
def test_live_execution_docker_install_test_lint_and_no_network(tmp_path: Path) -> None:
    lv = live(tmp_path, execution_backend="docker")
    try:
        _install_test_lint(lv, "docker")
        pid = lv.client.get("/api/projects", headers=lv.headers).json()[0]["id"]
        probe = lv.execute(pid, "run", command="python:net_probe.py")
        assert probe["status"] == "failed" and "NETWORK REACHABLE" not in (probe["output"] or "")
        print("network probe error:", (probe["error"] or "").strip().splitlines()[-1])
    finally:
        lv.client.__exit__(None, None, None)


def test_live_execution_host_runner_install_and_tests(tmp_path: Path) -> None:
    lv = live(tmp_path, execution_backend="host")
    try:
        _install_test_lint(lv, "host")
    finally:
        lv.client.__exit__(None, None, None)


@needs_docker
def test_live_execution_cloned_repository_tests_in_docker(tmp_path: Path) -> None:
    lv = live(tmp_path, execution_backend="docker", github_ai_summary=False)
    try:
        r = lv.client.post("/api/github/connect", json={"repository_url": "https://github.com/expressjs/cors",
                                                         "ai_summary": False}, headers=lv.headers)
        assert r.status_code == 202, r.text
        pid = r.json()["project"]["id"]
        assert lv.wait(r.json()["job_id"], 300)["status"] == "succeeded"
        installed = lv.execute(pid, "install", approve=True)
        assert installed["status"] == "succeeded", (installed["error"] or "")[-2000:]
        tested = lv.execute(pid, "test")
        print("results:", tested["details"].get("results", {}).get("summary"))
        assert tested["status"] == "succeeded", (tested["output"] or "")[-3000:]
        assert tested["details"]["results"]["summary"]["passed"] > 10
        root = Path(lv.client.get(f"/api/projects/{pid}", headers=lv.headers).json()["path"])
        assert not (root / "node_modules").exists()  # installs live in the sandbox copy, not the clone
    finally:
        lv.client.__exit__(None, None, None)


def test_live_execution_ai_debugging_fixes_a_failing_test(tmp_path: Path) -> None:
    base = Settings()
    if not any(getattr(base, f"{p}_api_key") for p in ("gemini", "groq", "openrouter")):
        pytest.skip("No external AI provider configured")
    lv = live(tmp_path, execution_backend="docker" if docker_running else "host")
    try:
        pid = lv.project("pricing", BUGGY_NODE)
        failed = lv.execute(pid, "test")
        assert failed["status"] == "failed"
        print("analysis:", json.dumps(failed["details"]["analysis"])[:600])
        r = lv.client.post(f"/api/projects/{pid}/debug", json={"execution_id": failed["id"]}, headers=lv.headers)
        assert r.status_code == 202, r.text
        mid = r.json()["modification"]["id"]
        job = lv.wait(r.json()["job_id"], 900)
        mod = lv.client.get(f"/api/projects/{pid}/changes/{mid}", headers=lv.headers).json()
        print("AI analysis:", mod["summary"], "| AI requests:", mod["ai_requests"], "| provider:",
              (mod["plan"] or {}).get("provider"), (mod["plan"] or {}).get("model"))
        assert job["status"] == "succeeded", f"{job['error']} / {mod['error']}"
        for f in mod["files"]:
            print(f["diff"])
        assert mod["approval_status"] == "pending"
        applied = lv.client.post(f"/api/projects/{pid}/changes/apply", json={
            "modification_id": mid, "run_tests": True, "allow_host_execution": True,
            "accept_validation_errors": True}, headers=lv.headers)
        assert applied.status_code == 200, applied.text
        tests = applied.json()["tests"]
        assert tests["executed"], tests
        lv.wait(tests["job_id"])
        rerun = lv.client.get(f"/api/projects/{pid}/executions/{tests['execution_id']}", headers=lv.headers).json()
        print("re-run:", rerun["status"], rerun["details"].get("results", {}).get("summary"))
        assert rerun["status"] == "succeeded", (rerun["output"] or "")[-2000:]
        assert lv.client.get(f"/api/projects/{pid}/changes/{mid}", headers=lv.headers).json()["execution_status"] == "passed"
    finally:
        lv.client.__exit__(None, None, None)
