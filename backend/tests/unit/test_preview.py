"""Opening a built app in the browser: static sites, running web apps (through this server), and the link's limits.

Real: files, processes (Node.js on this machine for the web app), the HTTP forwarding, the database.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from app.services.execution import preview
from app.services.execution.project_detector import detect_components
from tests.conftest import register_and_login
from tests.fakes import FakeAI
from tests.unit.test_execution_flow import Env, make_env

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")

STATIC_FILES = {
    "index.html": ("<!doctype html><html><head><title>Party</title><link rel='stylesheet' href='/style.css'></head>"
                   "<body><img src=\"/img/cake.svg\"><a href=\"//example.com/x\">x</a><script src='app.js'></script>"
                   "</body></html>"),
    "style.css": "body { background: url(/img/cake.svg) }",
    "app.js": "localStorage.setItem('guests', '3')",
    "img/cake.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
    ".env": "SECRET=do-not-serve",
}
SERVER_JS = """
const http = require('http')
http.createServer((req, res) => {
  if (req.url === '/api/hello') {
    res.writeHead(200, { 'Content-Type': 'application/json', 'Set-Cookie': 'a=b' })
    return res.end(JSON.stringify({ hello: 'world', cookie: req.headers.cookie || null,
                                    auth: req.headers.authorization || null }))
  }
  if (req.url === '/go') { res.writeHead(302, { Location: '/done' }); return res.end() }
  if (req.method === 'POST' && req.url === '/api/echo') {
    let body = ''
    req.on('data', (c) => { body += c })
    return req.on('end', () => { res.writeHead(201, { 'Content-Type': 'text/plain' }); res.end('got ' + body) })
  }
  res.writeHead(200, { 'Content-Type': 'text/html' })
  res.end('<html><head></head><body><script src="/app.js"></script><form action="/api/echo"></form></body></html>')
}).listen(Number(process.env.PORT), process.env.HOST)
"""
SERVER_FILES = {
    "package.json": json.dumps({"name": "party", "version": "1.0.0", "scripts": {"start": "node server.js"}}),
    "server.js": SERVER_JS,
}


@pytest.fixture
def static_env(tmp_path: Path, fake_ai: FakeAI):
    env = make_env(tmp_path, fake_ai, STATIC_FILES)
    yield env
    env.client.__exit__(None, None, None)


@pytest.fixture
def server_env(tmp_path: Path, fake_ai: FakeAI):
    env = make_env(tmp_path, fake_ai, SERVER_FILES)
    yield env
    env.client.__exit__(None, None, None)


def test_a_static_site_opens_sandboxed_without_signing_in(static_env: Env) -> None:
    info = static_env.get("preview")
    assert info["web_app"] is None and info["static_url"].startswith("/preview/")
    url = info["static_url"]
    page = static_env.client.get(url)  # no sign-in header: the link itself is the permission
    assert page.status_code == 200
    assert page.headers["content-security-policy"].startswith("sandbox allow-scripts")
    assert "allow-same-origin" not in page.headers["content-security-policy"]
    html = page.text
    assert f"href='{url}style.css'" in html and f'src="{url}img/cake.svg"' in html
    assert 'href="//example.com/x"' in html  # other sites are left alone
    assert html.index("<script>(function(){var P=") < html.index("<title>")  # the helper runs first
    css = static_env.client.get(url + "style.css")
    assert css.status_code == 200 and f"url({url}img/cake.svg)" in css.text
    assert static_env.client.get(url + "app.js").status_code == 200
    assert static_env.client.get(url + "img/cake.svg").status_code == 200


def test_the_link_never_reaches_hidden_or_outside_files(static_env: Env) -> None:
    url = static_env.get("preview")["static_url"]
    for bad in (".env", "img/../.env", "..%2F..%2Fapp.db", "%2e%2e/%2e%2e/app.db"):
        r = static_env.client.get(url + bad)
        assert r.status_code == 404 and "SECRET" not in r.text, bad
    forged = url.replace("/preview/", "/preview/x")
    assert "expired" in static_env.client.get(forged).text
    assert static_env.client.post(url + "index.html").status_code == 404


def test_a_link_for_another_users_project_does_not_work(static_env: Env) -> None:
    other = register_and_login(static_env.client, email="other@example.com")
    r = static_env.client.get(f"/api/projects/{static_env.pid}/preview", headers=other)
    assert r.status_code == 404
    token = preview.make_token(static_env.app.state.jwt_secret, static_env.pid, 999, 60)
    assert "no longer valid" in static_env.client.get(preview.base_path(token)).text
    expired = preview.make_token(static_env.app.state.jwt_secret, static_env.pid, 1, -10)
    assert "expired" in static_env.client.get(preview.base_path(expired)).text


def test_a_command_line_app_cannot_be_opened_as_a_web_page(tmp_path: Path, fake_ai: FakeAI) -> None:
    env = make_env(tmp_path, fake_ai, {"calc.py": "if __name__ == '__main__':\n    print(1)\n"})
    try:
        info = env.get("preview")
        assert info == {"static_url": None, "web_app": None}
        r = env.post("run", expect=400, allow_host_execution=True, preview=True)
        assert "prints its output" in r["detail"] if "detail" in r else str(r)
    finally:
        env.client.__exit__(None, None, None)


@needs_node
def test_a_running_web_app_is_reached_through_the_preview(server_env: Env) -> None:
    info = server_env.get("preview")
    assert info["static_url"] is None and info["web_app"]["command"] == "npm:start"
    out = server_env.post("run", allow_host_execution=True, preview=True, timeout_seconds=60,
                          command=info["web_app"]["command"])
    assert "<link>" in out["execution"]["command"] or "/preview/" not in out["execution"]["command"]
    try:
        deadline = time.monotonic() + 30
        status = server_env.get("status")
        while not status["listening"] and time.monotonic() < deadline:
            time.sleep(0.2)
            status = server_env.get("status")
        assert status["listening"], status
        url = status["preview_url"]
        assert url.startswith("/preview/")

        page = server_env.client.get(url)
        assert page.status_code == 200 and page.headers["content-security-policy"].startswith("sandbox")
        assert f'src="{url}app.js"' in page.text and f'action="{url}api/echo"' in page.text

        data = server_env.client.get(url + "api/hello", headers={**server_env.headers, "Cookie": "session=1"})
        assert data.json() == {"hello": "world", "cookie": None, "auth": None}  # the user's sign-in never reaches it
        assert "set-cookie" not in data.headers and data.headers["access-control-allow-origin"] == "*"
        # The app's own cookie (set above) and its own login header are kept, so signing in inside the app works.
        again = server_env.client.get(url + "api/hello", headers={"Authorization": "Bearer the-apps-own-token"})
        assert again.json() == {"hello": "world", "cookie": "a=b", "auth": "Bearer the-apps-own-token"}

        go = server_env.client.get(url + "go", follow_redirects=False)
        assert go.status_code == 302 and go.headers["location"] == url + "done"

        posted = server_env.client.post(url + "api/echo", content=b"cake")
        assert posted.status_code == 201 and posted.text == "got cake"
        assert server_env.client.options(url + "api/echo").status_code == 204
    finally:
        server_env.post(f"executions/{out['execution']['id']}/stop", expect=None)
        server_env.wait(out["job_id"])
    assert "isn't running" in server_env.client.get(url).text


def test_vite_dev_servers_get_the_preview_prefix(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (root / "package.json").write_text(json.dumps({"scripts": {"dev": "vite", "build": "vite build"},
                                                   "devDependencies": {"vite": "^5"}}), encoding="utf-8")
    (root / "index.html").write_text("<script type=module src=/src/main.jsx></script>", encoding="utf-8")
    comps = detect_components(root)
    assert preview.is_vite_command(root, comps[0], "npm:dev")
    assert preview.static_root(root, comps) is None  # needs its dev server, the raw page would not work


def test_root_relative_links_are_rewritten_once() -> None:
    base = "/preview/abc/"
    html = preview.rewrite_html("<html><head></head><a href='/preview/abc/x'>a</a><a href='/y'>b</a></html>", base)
    assert "href='/preview/abc/x'" in html and "href='/preview/abc/y'" in html
    assert "/preview/abc/preview/" not in html


def test_the_api_cors_rules_do_not_block_the_preview_page(static_env: Env) -> None:
    url = static_env.get("preview")["static_url"]
    pre = static_env.client.options(url + "api/x", headers={"Origin": "null", "Access-Control-Request-Method": "POST",
                                                             "Access-Control-Request-Headers": "content-type"})
    assert pre.status_code == 204 and pre.headers["access-control-allow-origin"] == "*"
    assert "content-type" in pre.headers["access-control-allow-headers"]
    api = static_env.client.options("/api/projects", headers={"Origin": "null", "Access-Control-Request-Method": "GET"})
    assert api.headers.get("access-control-allow-origin") != "*"  # the API itself stays closed to other sites


def test_an_app_with_nothing_at_its_root_opens_its_start_page(tmp_path: Path, fake_ai: FakeAI, monkeypatch) -> None:
    from fastapi.responses import HTMLResponse

    from app.api import preview as preview_api

    env = make_env(tmp_path, fake_ai, STATIC_FILES)
    try:
        monkeypatch.setattr(preview_api, "_target", lambda *a: {"port": 1, "keep_prefix": False, "static": None})
        found = {"docs"}

        async def fake_proxy(request, target, path, base, headers, project_id, *, probe=False):
            return HTMLResponse("ok" if path in found else "nope", status_code=200 if path in found else 404)

        monkeypatch.setattr(preview_api, "_proxy", fake_proxy)
        url = env.get("preview")["static_url"]
        opened = env.client.get(url, follow_redirects=False)
        assert opened.status_code == 307 and opened.headers["location"] == url + "docs"
        found.clear()
        assert env.client.get(url, follow_redirects=False).status_code == 404  # nothing anywhere: the app's own answer
    finally:
        env.client.__exit__(None, None, None)
