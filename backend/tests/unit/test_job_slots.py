"""Waiting jobs say they are waiting (with their place in line), and a running web app never holds the slot that
setup and tests use; when the app slots are full, starting another app says which app to stop."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from app.models.execution import Execution
from app.models.jobs import Job
from app.models.project import Project
from app.models.user import User
from app.services.jobs.job_store import JobStore
from app.services.jobs.runner import LocalJobRunner
from tests.conftest import register_and_login
from tests.unit.test_execution_flow import make_env


@pytest.mark.anyio
async def test_a_waiting_job_is_queued_with_its_place_in_line(db) -> None:
    store = JobStore(db)
    with db.session() as session:
        session.add(User(email="a@example.com", password_hash="x"))
    ids = [store.create(user_id=1, job_type="generation") for _ in range(3)]
    runner = LocalJobRunner(store, max_concurrency=1)
    release = asyncio.Event()

    async def work(_ctx):
        await release.wait()
        return {}

    for job_id in ids:
        runner.submit(job_id, work)
    await asyncio.sleep(0.05)
    assert store.get(ids[0]).status == "running"
    assert [runner.queue_position(j) for j in ids] == [None, 1, 2]
    second = store.get(ids[1])
    assert second.status == "queued" and second.message == "Waiting for another job to finish"

    runner.cancel(ids[2])  # stopped while waiting
    await asyncio.sleep(0.05)
    assert store.get(ids[2]).status == "cancelled" and runner.queue_position(ids[2]) is None
    release.set()
    await runner.wait(ids[0])
    await runner.wait(ids[1])
    assert [store.get(j).status for j in ids[:2]] == ["succeeded", "succeeded"]


def test_the_jobs_api_shows_the_place_in_line(tmp_path: Path, fake_ai) -> None:
    env = make_env(tmp_path, fake_ai, {"a.py": "print(1)\n"})
    try:
        job_id = env.app.state.jobs.create(user_id=1, job_type="generation", project_id=env.pid)
        env.app.state.runner._waiting.append(job_id)  # as if another job held the only slot
        job = env.client.get(f"/api/jobs/{job_id}", headers=env.headers).json()
        assert job["status"] == "queued" and job["queue_position"] == 1
        env.app.state.runner._waiting.remove(job_id)
    finally:
        env.client.__exit__(None, None, None)


WEB = {"requirements.txt": "fastapi\nuvicorn\n", "main.py": "from fastapi import FastAPI\napp = FastAPI()\n"}


def test_a_full_app_slot_names_the_running_app_at_once(tmp_path: Path, fake_ai) -> None:
    env = make_env(tmp_path, fake_ai, WEB, execution_max_running_apps=1)
    try:
        with env.app.state.db.session() as session:
            uid = session.get(Project, env.pid).user_id
            other = Project(user_id=uid, name="Notes app", project_type="generated", status="ready",
                            path=str(tmp_path / "notes"))
            session.add(other)
            session.flush()
            session.add(Job(id="app-a", user_id=uid, project_id=other.id, job_type="execution", status="running"))
            session.add(Execution(project_id=other.id, user_id=uid, job_id="app-a", kind="run", status="running",
                                  command="uvicorn main:app", details={"server": True}))
            other_id = other.id
        # pretend the libraries are installed, so the start gets as far as the slot check
        env.app.state.execution._installed = lambda *a, **k: {"backend": "host", "tools": []}
        r = env.client.post(f"/api/projects/{env.pid}/run", headers=env.headers,
                            json={"command": "uvicorn:main", "preview": True, "allow_host_execution": True})
        assert r.status_code == 409, r.text
        error = r.json()["error"]
        assert error["message"] == "Notes app is running. Stop it to start this one."
        assert error["details"]["reason"] == "app_running" and error["details"]["project_id"] == other_id

        # someone else's app: no names, just "try again"
        bob = register_and_login(env.client, "bob@example.com")
        with env.app.state.db.session() as session:
            bob_id = session.query(User).filter_by(email="bob@example.com").one().id
            shutil.copytree(env.root, tmp_path / "bob")
            bobs = Project(user_id=bob_id, name="Bob's", project_type="generated", status="ready",
                           path=str(tmp_path / "bob"))
            session.add(bobs)
            session.flush()
            bobs_id = bobs.id
        r = env.client.post(f"/api/projects/{bobs_id}/run", headers=bob,
                            json={"command": "uvicorn:main", "preview": True, "allow_host_execution": True})
        assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "server_busy"
        assert "Notes app" not in r.text
    finally:
        env.client.__exit__(None, None, None)


def _another_app_running(env, tmp_path: Path) -> None:
    with env.app.state.db.session() as session:
        uid = session.get(Project, env.pid).user_id
        other = Project(user_id=uid, name="BillEasy", project_type="generated", status="ready",
                        path=str(tmp_path / "billeasy"))
        session.add(other)
        session.flush()
        session.add(Job(id="app-b", user_id=uid, project_id=other.id, job_type="execution", status="running"))
        session.add(Execution(project_id=other.id, user_id=uid, job_id="app-b", kind="run", status="running",
                              command="uvicorn main:app", details={"server": True}))


def test_setup_for_an_app_says_at_once_that_another_app_is_running(tmp_path: Path, fake_ai) -> None:
    """Seen live: "BillEasy is running" only came after 2-4 minutes of setup. It must come before the setup."""
    env = make_env(tmp_path, fake_ai, WEB, execution_max_running_apps=1)
    try:
        _another_app_running(env, tmp_path)
        r = env.client.post(f"/api/projects/{env.pid}/install", headers=env.headers,
                            json={"approve": True, "allow_host_execution": True,
                                  "then_run": {"command": "uvicorn:main", "preview": True}})
        assert r.status_code == 409, r.text
        assert r.json()["error"]["message"] == "BillEasy is running. Stop it to start this one."
        assert r.json()["error"]["details"]["reason"] == "app_running"
        with env.app.state.db.session() as session:  # no setup was started
            assert session.query(Execution).filter_by(project_id=env.pid).count() == 0
    finally:
        env.client.__exit__(None, None, None)


def test_the_app_starts_by_itself_when_its_setup_is_done(tmp_path: Path, fake_ai) -> None:
    """The person may leave the page during setup: the server starts the app, not the browser."""
    env = make_env(tmp_path, fake_ai, WEB)
    service = env.app.state.execution
    try:
        with env.app.state.db.session() as session:
            uid = session.get(Project, env.pid).user_id
            session.add(Job(id="setup-1", user_id=uid, project_id=env.pid, job_type="execution", status="running"))
            setup = Execution(project_id=env.pid, user_id=uid, job_id="setup-1", kind="install", status="running",
                              backend="host", command="pip install",
                              details={"component": "", "stack": "python",
                                       "then_run": {"command": "uvicorn:main", "args": [], "timeout_seconds": None,
                                                    "preview": True}})
            session.add(setup)
            session.flush()
            setup_id = setup.id
        service._installed = lambda *a, **k: {"backend": "host", "tools": []}
        submitted = []
        service.submit = lambda *ids: submitted.append(ids)
        # the setup job is still "running" while it starts the app: that must not block the start
        outcome = service._start_after_install(setup_id, {"status": "succeeded"})
        assert "next_error" not in outcome, outcome
        assert outcome["next_job_id"] and submitted == [(outcome["next_execution_id"], outcome["next_job_id"])]
        with env.app.state.db.session() as session:
            run = session.get(Execution, outcome["next_execution_id"])
            assert run.kind == "run" and run.project_id == env.pid and "uvicorn" in run.command
    finally:
        env.client.__exit__(None, None, None)
