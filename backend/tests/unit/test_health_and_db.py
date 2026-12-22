from __future__ import annotations

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

import app.models  # noqa: F401
from app.database.connection import Base, Database
from app.models import Job, Project, UsageRecord, User
from app.core.security import hash_password


def test_health_ok(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"]["ok"] is True
    assert all(body["workspaces"].values())


def test_health_reports_degraded_when_db_down(client):
    client.app.state.db.ping = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["database"] == {"ok": False, "error": "RuntimeError"}


def test_system_health_reports_tools(client):
    body = client.get("/api/health/system").json()
    for key in ("python", "git", "node", "npm", "docker_cli", "docker_daemon", "redis"):
        assert "available" in body[key] and "detail" in body[key]
    assert body["python"]["available"] is True


def test_openapi_docs_available(client):
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("/api/health", "/api/ai/status", "/api/ai/models/select", "/api/users/login"):
        assert path in paths


def test_migrations_match_models(db: Database):
    """The Alembic migration must create exactly the schema the ORM models declare."""
    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    tables = set(inspect(db.engine).get_table_names())
    assert {"users", "projects", "conversations", "modifications", "executions", "usage_records", "jobs",
            "user_ai_preferences"} <= tables


def test_foreign_keys_enforced_and_cascade(db: Database):
    with db.session() as s:
        user = User(email="fk@example.com", password_hash=hash_password("x"))
        s.add(user)
        s.flush()
        s.add(Project(user_id=user.id, name="p1", project_type="generated", path="/tmp/p1"))
        s.add(UsageRecord(user_id=user.id, provider="groq", model="m", status="success"))
        user_id = user.id
    with pytest.raises(IntegrityError):
        with db.session() as s:
            s.add(Project(user_id=9999, name="orphan", project_type="generated", path="/tmp/orphan"))
    with db.session() as s:
        s.delete(s.get(User, user_id))
    with db.session() as s:
        assert s.scalars(select(Project)).all() == []  # cascaded
        usage = s.scalars(select(UsageRecord)).one()
        assert usage.user_id is None  # SET NULL keeps usage history


def test_check_constraints(db: Database):
    with pytest.raises(IntegrityError):
        with db.session() as s:
            s.add(User(email="bad@example.com", password_hash="x", status="weird"))
    with db.session() as s:
        user = User(email="job@example.com", password_hash="x")
        s.add(user)
        s.flush()
        uid = user.id
    with pytest.raises(IntegrityError):
        with db.session() as s:
            s.add(Job(user_id=uid, job_type="generate", progress=150))




def test_request_session_commits_before_the_response_is_sent(settings, fake_ai) -> None:
    """Regression: with FastAPI's default dependency scope the commit ran after the response
    was sent, so a client saw "204 deleted" before the deletion was saved (found live: the next
    request still counted the deleted project). Checked from the outside: at the moment the
    response starts, an independent connection must already see the change."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import create_app
    from app.models.project import Project
    from tests.conftest import register_and_login

    seen_at_response: list[int] = []
    app = create_app(settings, ai_transport=fake_ai.transport())
    observer = create_engine(settings.resolved_database_url)
    inner = app.build_middleware_stack

    def stack():
        downstream = inner()

        async def asgi(scope, receive, send):
            async def observing_send(message):
                if message["type"] == "http.response.start" and scope.get("method") == "DELETE":
                    with observer.connect() as conn:
                        seen_at_response.append(conn.execute(text("SELECT count(*) FROM projects")).scalar_one())
                await send(message)
            await downstream(scope, receive, observing_send)
        return asgi

    app.build_middleware_stack = stack
    try:
        with TestClient(app) as client:
            headers = register_and_login(client)
            folder = settings.generated_projects_dir / "u1" / "1-demo"
            folder.mkdir(parents=True)
            with app.state.db.session() as session:
                session.add(Project(user_id=1, name="demo", project_type="generated", status="ready", path=str(folder)))
            response = client.delete("/api/projects/1", params={"confirm": "demo"}, headers=headers)
            assert response.status_code == 204, response.text
    finally:
        observer.dispose()
    assert seen_at_response == [0], "the deletion was not committed when the 204 response started"
