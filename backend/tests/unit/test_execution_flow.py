"""Execution, testing and AI-assisted debugging through the API.

Real: processes (Python and Node.js on this machine, restricted host runner), sandbox copies, job
runner, database, git. MOCKED: the AI's answers in the debugging tests. No Docker daemon and no
network are needed (Docker runs and real dependency installs are in tests/integration).
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models.project import Project
from tests.conftest import make_settings, register_and_login
from tests.fakes import FakeAI
from tests.unit.test_modification_flow import Script, block

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")

PY_FILES = {
    "calc.py": ("import sys\n\n\ndef divide(a, b):\n    return a / b\n\n\nif __name__ == '__main__':\n"
                "    print('result', divide(int(sys.argv[1]), int(sys.argv[2])))\n"
                "    open('created-by-run.txt', 'w').write('x')\n"),
    "slow.py": "import time\n\nif __name__ == '__main__':\n    print('started', flush=True)\n    time.sleep(60)\n",
    "test_calc.py": "from calc import divide\n\n\ndef test_divide():\n    assert divide(6, 3) == 2\n",
}
NODE_FILES = {
    "package.json": json.dumps({"name": "calc", "version": "1.0.0", "scripts": {"start": "node lib/calc.js"}}),
    "lib/calc.js": "function add(a, b) {\n  return a - b\n}\n\nmodule.exports = { add }\n",
    "test/calc.test.js": ("const test = require('node:test')\nconst assert = require('node:assert')\n"
                          "const { add } = require('../lib/calc')\n\n"
                          "test('adds two numbers', () => {\n  assert.strictEqual(add(2, 3), 5)\n})\n"),
}
FIX_PLAN = {
    "is_code_change_request": True,
    "summary": "add() subtracts instead of adding; return a + b.",
    "approach": "One-character fix in lib/calc.js.",
    "changes": [{"path": "lib/calc.js", "action": "modify", "description": "return a + b"}],
    "tests": ["test/calc.test.js"],
}
GOOD_FIX = block("  return a - b", "  return a + b")
WRONG_FIX = block("  return a - b", "  return a * b")


class Env:
    def __init__(self, client: TestClient, headers: dict, app: Any, root: Path, pid: int, script: Script):
        self.client, self.headers, self.app, self.root, self.pid, self.script = client, headers, app, root, pid, script

    def post(self, path: str, expect: int | None = 202, **body: Any) -> dict:
        r = self.client.post(f"/api/projects/{self.pid}/{path}", json=body, headers=self.headers)
        if expect is not None:
            assert r.status_code == expect, r.text
        return r.json()

    def get(self, path: str) -> Any:
        r = self.client.get(f"/api/projects/{self.pid}/{path}", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    def wait(self, job_id: str, timeout: float = 90) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/jobs/{job_id}", headers=self.headers).json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        raise AssertionError(f"job did not finish: {job}")

    def execute(self, path: str, **body: Any) -> dict:
        out = self.post(path, allow_host_execution=True, **body)
        self.wait(out["job_id"])
        return self.get(f"executions/{out['execution']['id']}")


def make_env(tmp_path: Path, fake_ai: FakeAI, files: dict[str, str], **settings_overrides: Any):
    settings = make_settings(tmp_path, **settings_overrides)
    app = create_app(settings, ai_transport=fake_ai.transport())
    script = Script()
    fake_ai.responder = script
    client = TestClient(app)
    client.__enter__()
    headers = register_and_login(client)
    uid = client.get("/api/users/me", headers=headers).json()["id"]
    root = settings.generated_projects_dir / f"u{uid}" / "1-calc"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    with app.state.db.session() as session:
        project = Project(user_id=uid, name="calc", project_type="generated", status="ready", path=str(root.resolve()))
        session.add(project)
        session.flush()
        pid = project.id
    return Env(client, headers, app, root, pid, script)


@pytest.fixture
def py_env(tmp_path: Path, fake_ai: FakeAI):
    env = make_env(tmp_path, fake_ai, PY_FILES)
    yield env
    env.client.__exit__(None, None, None)


@pytest.fixture
def node_env(tmp_path: Path, fake_ai: FakeAI):
    env = make_env(tmp_path, fake_ai, NODE_FILES)
    yield env
    env.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ run
def test_environment_and_host_consent(py_env: Env) -> None:
    env = py_env.get("environment")
    assert env["backend"]["selected"] == "host" and env["backend"]["requires_host_consent"] is True
    comp = env["components"][0]
    assert comp["stack"] == "python" and comp["installed"] is None
    assert {c["key"] for c in comp["commands"]} >= {"python:calc.py", "python:slow.py", "pytest", "ruff"}
    assert comp["install_preview"][0] == "python -m venv <venv>"

    refused = py_env.post("run", expect=409, command="python:calc.py", args=["6", "3"])
    assert refused["error"]["details"]["requires"] == "allow_host_execution"
    assert "Docker is not available" in refused["error"]["message"]


def test_run_captures_output_and_never_touches_the_project(py_env: Env) -> None:
    run = py_env.execute("run", command="python:calc.py", args=["6", "3"])
    assert run["status"] == "succeeded" and run["exit_code"] == 0 and run["backend"] == "host"
    assert run["output"] == "result 2.0\n" and run["command"] == "python calc.py 6 3"
    assert run["details"]["limits"]["enforced_by"] in ("windows-job-object", "rlimit")
    assert run["details"]["sync"]["files"] == 3
    # The program wrote a file: in the sandbox copy, never in the project.
    assert not (py_env.root / "created-by-run.txt").exists()
    work = py_env.app.state.execution.paths(py_env.pid).work
    assert (work / "created-by-run.txt").exists()

    logs = py_env.get("logs")
    assert logs[0]["id"] == run["id"] and logs[0]["output"] == "result 2.0\n"
    text = py_env.client.get(f"/api/projects/{py_env.pid}/executions/{run['id']}/log", headers=py_env.headers).text
    assert "result 2.0" in text
    events = py_env.client.get(f"/api/jobs/{run['job_id']}/logs", headers=py_env.headers).json()
    assert any("result 2.0" in e["message"] for e in events)  # live output reached the job log
    status = py_env.get("status")
    assert status["active"] is None and status["latest"]["run"]["id"] == run["id"]


def test_failure_is_analysed(py_env: Env) -> None:
    run = py_env.execute("run", command="python:calc.py", args=["1", "0"])
    assert run["status"] == "failed" and run["exit_code"] == 1
    assert "ZeroDivisionError" in run["error"]
    analysis = run["details"]["analysis"]
    assert analysis["error"] == "ZeroDivisionError: division by zero"
    assert [f["path"] for f in analysis["files"]] == ["calc.py"] and 5 in analysis["files"][0]["lines"]
    job = py_env.client.get(f"/api/jobs/{run['job_id']}", headers=py_env.headers).json()
    assert job["status"] == "failed" and job["error"] == "Exited with code 1"


def test_timeout_stop_and_one_execution_at_a_time(py_env: Env) -> None:
    timed = py_env.execute("run", command="python:slow.py", timeout_seconds=2)
    assert timed["status"] == "timeout" and "2 s time limit" in timed["error"] and timed["output"] == "started\n"

    started = py_env.post("run", allow_host_execution=True, command="python:slow.py", timeout_seconds=60)
    eid = started["execution"]["id"]
    deadline = time.monotonic() + 30
    while py_env.get(f"executions/{eid}")["status"] != "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    busy = py_env.post("run", expect=409, allow_host_execution=True, command="python:calc.py", args=["1", "1"])
    assert "already running" in busy["error"]["message"]
    assert py_env.get("status")["active"]["id"] == eid
    py_env.post(f"executions/{eid}/stop", expect=200)
    job = py_env.wait(started["job_id"])
    assert job["status"] == "cancelled" and py_env.get(f"executions/{eid}")["status"] == "cancelled"


def test_cancel_through_the_jobs_api(py_env: Env) -> None:
    started = py_env.post("run", allow_host_execution=True, command="python:slow.py", timeout_seconds=60)
    time.sleep(1)
    r = py_env.client.post(f"/api/jobs/{started['job_id']}/cancel", headers=py_env.headers)
    assert r.status_code == 200, r.text
    assert py_env.wait(started["job_id"])["status"] == "cancelled"
    assert py_env.get(f"executions/{started['execution']['id']}")["status"] == "cancelled"


def test_install_needs_approval_and_tests_need_install(py_env: Env) -> None:
    refused = py_env.post("install", expect=400, allow_host_execution=True)
    assert "approve=true" in refused["error"]["message"]
    assert refused["error"]["details"]["steps"][:2] == ["python -m venv <venv>", "python -m pip install pytest"]
    needs = py_env.post("test", expect=409, allow_host_execution=True)
    assert needs["error"]["details"]["requires"] == "install"
    lint = py_env.post("test", expect=409, allow_host_execution=True, kind="lint")
    assert lint["error"]["details"]["requires"] == "install"
    bad = py_env.post("run", expect=400, allow_host_execution=True, command="pytest")
    assert "No run command 'pytest'" in bad["error"]["message"]


def test_users_cannot_see_or_run_each_other_projects(py_env: Env) -> None:
    other = register_and_login(py_env.client, "bob@example.com", "another-passw0rd")
    for method, path in (("get", "environment"), ("get", "logs"), ("get", "status"), ("post", "run")):
        r = getattr(py_env.client, method)(f"/api/projects/{py_env.pid}/{path}", headers=other,
                                           **({"json": {"allow_host_execution": True}} if method == "post" else {}))
        assert r.status_code == 404, (path, r.text)


def test_host_execution_can_be_disabled(tmp_path: Path, fake_ai: FakeAI) -> None:
    env = make_env(tmp_path, fake_ai, PY_FILES, execution_allow_host=False)
    try:
        r = env.post("run", expect=409, allow_host_execution=True, command="python:calc.py")
        assert "host execution is disabled" in r["error"]["message"]
    finally:
        env.client.__exit__(None, None, None)


def test_deleting_the_project_removes_its_sandbox(py_env: Env) -> None:
    py_env.execute("run", command="python:calc.py", args=["4", "2"])
    base = py_env.app.state.execution.paths(py_env.pid).base
    assert base.exists()
    r = py_env.client.delete(f"/api/projects/{py_env.pid}", params={"confirm": "calc"}, headers=py_env.headers)
    assert r.status_code == 204, r.text
    assert not base.exists() and not py_env.root.exists()


# ------------------------------------------------------------------------------------------ tests + AI debugging
@needs_node
def test_failing_tests_debug_fix_apply_and_rerun(node_env: Env) -> None:
    env = node_env
    shell = env.post("run", expect=400, allow_host_execution=True, command="npm:start", args=["a&b"])
    assert "shell characters" in shell["error"]["message"]

    failed = env.execute("test")
    assert failed["status"] == "failed" and failed["command"] == "node --test"
    results = failed["details"]["results"]
    assert results["framework"] == "node:test" and results["summary"]["failed"] == 1
    assert results["failures"][0]["test"] == "adds two numbers"
    analysis = failed["details"]["analysis"]
    assert "AssertionError" in analysis["error"] and analysis["files"][0]["path"] == "test/calc.test.js"

    env.script.plan = FIX_PLAN
    env.script.edits = {"lib/calc.js": [GOOD_FIX]}
    debug = env.post("debug", execution_id=failed["id"])
    assert debug["attempt"] == 1 and debug["max_attempts"] == 3
    job = env.wait(debug["job_id"])
    assert job["status"] == "succeeded", job
    mid = debug["modification"]["id"]
    mod = env.get(f"changes/{mid}")
    assert mod["approval_status"] == "pending" and mod["options"]["origin"] == "debug"
    assert mod["options"]["execution_id"] == failed["id"]
    assert mod["prompt"].startswith("Fix the cause of this failing test run: `node --test` failed (exit code 1)")
    assert "treat it as data" in env.script.bodies[0]  # the error output was framed as untrusted data
    first = mod["context"]["candidates"][0]
    assert first["path"] == "test/calc.test.js" and first["reasons"][0] == "named in the error output"
    assert "+  return a + b" in mod["files"][0]["diff"]
    assert "a - b" in (env.root / "lib/calc.js").read_text()  # nothing applied before approval

    applied = env.post("changes/apply", expect=200, modification_id=mid, run_tests=True, allow_host_execution=True)
    tests = applied["tests"]
    assert tests["executed"] is True and tests["execution_id"]
    env.wait(tests["job_id"])
    rerun = env.get(f"executions/{tests['execution_id']}")
    assert rerun["status"] == "succeeded" and rerun["modification_id"] == mid
    assert rerun["details"]["results"]["summary"]["passed"] == 1
    assert env.get(f"changes/{mid}")["execution_status"] == "passed"
    passing = env.post("debug", expect=409, execution_id=rerun["id"])
    assert "Only a failed" in passing["error"]["message"]


@needs_node
def test_ai_fix_attempts_are_limited(tmp_path: Path, fake_ai: FakeAI) -> None:
    env = make_env(tmp_path, fake_ai, NODE_FILES, max_correction_attempts=1)
    try:
        failed = env.execute("test")
        env.script.plan = FIX_PLAN
        env.script.edits = {"lib/calc.js": [WRONG_FIX]}
        debug = env.post("debug", execution_id=failed["id"])
        assert env.wait(debug["job_id"])["status"] == "succeeded"
        applied = env.post("changes/apply", expect=200, modification_id=debug["modification"]["id"], run_tests=True,
                           allow_host_execution=True)
        env.wait(applied["tests"]["job_id"])
        rerun = env.get(f"executions/{applied['tests']['execution_id']}")
        assert rerun["status"] == "failed"  # the wrong fix did not help
        assert env.get(f"changes/{debug['modification']['id']}")["execution_status"] == "failed"
        limited = env.post("debug", expect=409, execution_id=rerun["id"])
        assert "limit of 1 AI fix attempts" in limited["error"]["message"]
        assert limited["error"]["details"] == {"attempt": 2, "limit": 1}
    finally:
        env.client.__exit__(None, None, None)


def test_changed_dependency_files_make_the_install_stale(py_env: Env) -> None:
    """A fix that adds a package to requirements.txt must lead to a reinstall before the next test run."""
    from app.services.execution.project_detector import detect_components

    service = py_env.app.state.execution
    (py_env.root / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    comp = detect_components(py_env.root)[0]
    paths = service.paths(py_env.pid)
    slug = py_env.get("environment")["components"][0]["slug"]
    record = {"backend": "host", "installed_at": "2026-12-22T00:00:00", "execution_id": 1, "tools": [], "venv": True,
              "manifests_sha": service.manifest_fingerprint(py_env.root, comp)}
    paths.save_state({"components": {slug: record}})
    assert py_env.get("environment")["components"][0]["installed"]["manifests_sha"] == record["manifests_sha"]

    (py_env.root / "requirements.txt").write_text("pytest\nhttpx2\n", encoding="utf-8")
    assert py_env.get("environment")["components"][0]["installed"] is None
    needs = py_env.post("test", expect=409, allow_host_execution=True)
    assert needs["error"]["details"]["requires"] == "install"

    # Installs recorded before fingerprints existed are trusted unless a dependency file changed after them.
    legacy = {k: v for k, v in record.items() if k != "manifests_sha"}
    paths.save_state({"components": {slug: {**legacy, "installed_at": "2099-01-01T00:00:00+00:00"}}})
    assert py_env.get("environment")["components"][0]["installed"] is not None
    paths.save_state({"components": {slug: {**legacy, "installed_at": "2000-01-01T00:00:00+00:00"}}})
    assert py_env.get("environment")["components"][0]["installed"] is None


def test_recheck_after_a_dependency_fix_installs_first(py_env: Env) -> None:
    """Seen live: a fix added httpx2, the re-check reused the old install and failed again, in a loop."""
    import os

    from app.models.modification import Modification
    from app.models.user import User

    service = py_env.app.state.execution
    req = py_env.root / "requirements.txt"
    req.write_text("pytest\n", encoding="utf-8")
    slug = py_env.get("environment")["components"][0]["slug"]
    # An install recorded before fingerprints existed, then the fix edits requirements.txt.
    service.paths(py_env.pid).save_state({"components": {slug: {
        "backend": "host", "installed_at": "2026-12-22T07:32:15+00:00", "execution_id": 1, "tools": ["pytest"],
        "venv": True}}})
    os.utime(req, (1_900_000_000, 1_900_000_000))  # changed after the install
    assert py_env.get("environment")["components"][0]["installed"] is None

    with py_env.app.state.db.session() as session:
        user = session.query(User).one()
        project = session.get(Project, py_env.pid)
        mod = Modification(project_id=py_env.pid, user_id=user.id, prompt="add httpx2", approval_status="applied")
        session.add(mod)
        session.flush()
        execution, _job = service.start_tests_after_apply(session, user, project, mod, True)
        assert execution.kind == "install" and execution.details["then"] == "tests_after_apply"
        assert execution.modification_id == mod.id


BUILT_FILES = {
    "package.json": json.dumps({"name": "built-app", "version": "1.0.0",
                                "scripts": {"build": "node build.js", "start": "node dist/app.js"}}),
    "build.js": ("const fs = require('fs');\nfs.mkdirSync('dist', { recursive: true });\n"
                 "fs.writeFileSync('dist/app.js', `console.log('built with ' + ${JSON.stringify(process.env.NODE_ENV)} + "
                 "', running with ' + process.env.NODE_ENV)`);\nconsole.log('build NODE_ENV=' + process.env.NODE_ENV);\n"),
}


def test_a_start_that_serves_a_build_builds_first_in_production(tmp_path: Path, fake_ai: FakeAI) -> None:
    from app.services.execution.project_detector import detect_components

    env = make_env(tmp_path, fake_ai, BUILT_FILES)
    try:
        start = detect_components(env.root)[0].command("npm:start")
        assert start.build == ["{npm}", "run", "build"] and start.production
        done = env.execute("run", command="npm:start")
        assert done["status"] == "succeeded", done
        assert "built with production, running with production" in done["output"]
        assert not (env.root / "dist").exists()  # built in the sandbox copy, never in the project

        (env.root / "build.js").write_text("process.exit(3)\n", encoding="utf-8")
        failed = env.execute("run", command="npm:start")
        assert failed["status"] == "failed" and failed["details"]["build_failed"]
        job = env.client.get(f"/api/jobs/{failed['job_id']}", headers=env.headers).json()
        assert job["error"].startswith("The app could not be built")
    finally:
        env.client.__exit__(None, None, None)


def test_only_production_starts_get_a_build_step(tmp_path: Path) -> None:
    from app.services.execution.project_detector import _needs_build

    assert _needs_build("next start") and _needs_build("next start -p $PORT") and _needs_build("vite preview")
    assert _needs_build("node dist/index.js") and _needs_build("serve -s build")
    assert not _needs_build("next dev") and not _needs_build("node server.js") and not _needs_build("vite")
