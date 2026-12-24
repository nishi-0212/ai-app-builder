"""Data survives a restart when it is on lasting storage, and the app says clearly when it is not."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi.testclient import TestClient

from app.core import storage
from app.main import create_app
from app.models.project import Project
from tests.conftest import make_settings, register_and_login


def test_accounts_and_projects_are_still_there_after_a_restart(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        headers = register_and_login(client)
        folder = settings.generated_projects_dir / "u1" / "keep-me"
        folder.mkdir(parents=True)
        (folder / "main.py").write_text("print('hi')\n", encoding="utf-8")
        before = client.get("/api/users/me", headers=headers).json()
        with client.app.state.db.session() as session:
            session.add(Project(user_id=before["id"], name="Keep me", project_type="generated", status="ready",
                                path=str(folder.resolve())))
    with TestClient(create_app(make_settings(tmp_path))) as client:  # the server restarts on the same storage
        response = client.post("/api/users/login", json={"email": "alice@example.com", "password": "s3cure-passw0rd"})
        assert response.status_code == 200
        assert response.json()["user"]["id"] == before["id"]
        token = {"Authorization": f"Bearer {response.json()['access_token']}"}
        assert [p["name"] for p in client.get("/api/projects", headers=token).json()] == ["Keep me"]
        assert (folder / "main.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_a_temporary_container_disk_is_reported_and_warned_about(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(storage, "_on_windows", lambda: False)
    monkeypatch.setattr(storage, "_in_container", lambda: True)
    monkeypatch.setattr(storage, "_mount_point", lambda path: Path("/"))  # Render free plan: no disk attached
    settings = make_settings(tmp_path, log_level="INFO")
    status = storage.storage_status(settings)
    assert not status.persistent and "wiped on every restart" in status.reason
    with caplog.at_level(logging.WARNING), TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["storage"]["persistent"] is False
        assert client.get("/api/users/auth-options").json()["storage_persistent"] is False
    assert any("DATA WILL BE LOST ON RESTART" in r.getMessage() for r in caplog.records)


def test_an_attached_disk_counts_as_lasting(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(storage, "_on_windows", lambda: False)
    monkeypatch.setattr(storage, "_in_container", lambda: True)
    monkeypatch.setattr(storage, "_mount_point", lambda path: Path("/data"))
    assert storage.storage_status(make_settings(tmp_path)).persistent


def test_the_owner_can_state_it(tmp_path: Path) -> None:
    status = storage.storage_status(make_settings(tmp_path, storage_persistent=False))
    assert not status.persistent and status.reason == "STORAGE_PERSISTENT is set"
