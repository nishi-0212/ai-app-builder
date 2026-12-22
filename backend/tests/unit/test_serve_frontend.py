"""One process can serve the built web app next to the API (production mode)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (dist / "robots.txt").write_text("User-agent: *", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside dist", encoding="utf-8")
    return dist


def test_serves_the_app_without_shadowing_the_api(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, serve_frontend=True, frontend_dist_dir=_dist(tmp_path))
    with TestClient(create_app(settings)) as client:
        for path in ("/", "/projects/3/test", "/settings/usage"):  # browser-side routes load the app
            r = client.get(path)
            assert r.status_code == 200 and "id=root" in r.text
            assert r.headers["cache-control"] == "no-cache"
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/robots.txt").text == "User-agent: *"
        assert client.get("/api/health").json()["status"]  # the API still answers
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        for path in ("/api/nope", "/api/projects/99/nope", "/docs/nope"):  # unknown API paths stay 404
            assert client.get(path).status_code == 404
        assert client.post("/projects").status_code in (404, 405)  # only GET serves the page
        r = client.get("/..%2fsecret.txt")  # never read outside dist/
        assert "outside dist" not in r.text


def test_off_by_default_and_safe_when_not_built(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path))) as client:
        assert client.get("/").status_code == 404
    missing = make_settings(tmp_path, serve_frontend=True, frontend_dist_dir=tmp_path / "nothing")
    with TestClient(create_app(missing)) as client:
        assert client.get("/").status_code == 404
        assert client.get("/api/health").status_code == 200
