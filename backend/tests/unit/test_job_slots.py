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
