"""Connect GitHub: sign in on GitHub once, then send the AI's changes (always as a new branch and a pull request).

GitHub's sign-in and REST API are fakes; pushes go to a local fixture repository (as in test_send_to_github)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.models.user import User
from app.services.github.github_account import DEFAULT_RETURN, safe_return
from tests.unit.test_github_connect import TOKEN, Env, commit_files, env, fixture_repo, git  # noqa: F401 (fixtures)
from tests.unit.test_send_to_github import FakeGitHub, branches, imported, send

ACCOUNT_TOKEN = TOKEN  # the fixture repository accepts this token, so a push with the account works


class FakeGitHubWithSignIn(FakeGitHub):
    def __init__(self) -> None:
        super().__init__()
        self.codes = {"good-code": ACCOUNT_TOKEN}
        self.revoked: list[Any] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/login/oauth/access_token":
            form = parse_qs(request.content.decode())
            assert form["client_secret"] == ["shh-secret"] and form["client_id"] == ["client-123"]
            token = self.codes.pop(form["code"][0], None)
            return httpx.Response(200, json={"access_token": token, "scope": "repo"} if token
                                  else {"error": "bad_verification_code"})
        if path == "/user":
            ok = request.headers.get("authorization") == f"Bearer {ACCOUNT_TOKEN}"
            return httpx.Response(200 if ok else 401, json={"login": "octo-cat"} if ok else {})
        if request.method == "DELETE" and path == "/applications/client-123/grant":
            self.revoked.append(request.headers.get("authorization", "").startswith("Basic "))
            return httpx.Response(204)
        return super().handle(request)


@pytest.fixture
def gh(env: Env) -> FakeGitHubWithSignIn:
    fake = FakeGitHubWithSignIn()
    env.client.app.state.github.api.transport = httpx.MockTransport(fake.handle)
    settings = env.client.app.state.settings
    settings.github_oauth_client_id = "client-123"
    settings.github_oauth_client_secret = SecretStr("shh-secret")
    return fake


def start(env: Env, return_to: str = "/projects/1/history") -> str:
    r = env.get("/api/github/oauth/start", return_to=return_to)
    assert r.status_code == 200, r.text
    url = urlsplit(r.json()["url"])
    assert url.netloc == "github.com" and url.path == "/login/oauth/authorize"
    query = parse_qs(url.query)
    assert query["client_id"] == ["client-123"] and query["scope"] == ["repo"]
    return query["state"][0]


def callback(env: Env, **params: str) -> str:
    r = env.client.get("/api/github/oauth/callback", params=params, follow_redirects=False)  # no sign-in header
    assert r.status_code == 303, r.text
    return r.headers["location"]


def connect(env: Env) -> None:
    assert callback(env, code="good-code", state=start(env)) == "/projects/1/history?github=connected"


def test_connecting_stores_the_account_encrypted(env: Env, gh: FakeGitHubWithSignIn) -> None:
    assert env.get("/api/github/account").json() == {"available": True, "connected": False, "login": None,
                                                     "connected_at": None}
    connect(env)
    account = env.get("/api/github/account").json()
    assert account["connected"] is True and account["login"] == "octo-cat"
    with env.client.app.state.db.session() as session:
        stored = session.query(User).one().github_token
    assert stored and ACCOUNT_TOKEN not in stored  # encrypted
    assert ACCOUNT_TOKEN not in str(account)


def test_a_forged_reused_or_refused_sign_in_connects_nothing(env: Env, gh: FakeGitHubWithSignIn) -> None:
    assert "github=error" in callback(env, code="good-code", state="not-a-real-state")
    state = start(env)
    assert "github=error" in callback(env, code="unknown-code", state=state)  # GitHub refused the code
    assert "github=error" in callback(env, error="access_denied", state=state)  # the person said no
    assert env.get("/api/github/account").json()["connected"] is False


def test_only_pages_of_this_app_are_returned_to() -> None:
    assert safe_return("/projects/3/history") == "/projects/3/history"
    for bad in ("//evil.example", "https://evil.example", "\\\\evil", None, "", "projects"):
        assert safe_return(bad) == DEFAULT_RETURN


def test_changes_are_sent_with_the_connected_account(env: Env, gh: FakeGitHubWithSignIn) -> None:
    pid, root = imported(env)
    commit_files(root, {"backend/app/dark.py": "DARK = True\n"}, "AI modification #1: Add a dark mode")
    status = env.get(f"/api/github/{pid}/send").json()
    assert status["connect_available"] and not status["account_connected"]
    assert send(env, pid, 400, confirm=True)["error"]["message"] == "Connect your GitHub account first, so the changes can be sent."
    connect(env)
    status = env.get(f"/api/github/{pid}/send").json()
    assert status["account_connected"] and status["account_login"] == "octo-cat"
    main_before = git(env.fixture, "rev-parse", "main")
    out = send(env, pid, confirm=True)  # no token typed: the connected account is used
    assert out["number"] == 7 and out["branch"] in branches(env.fixture)
    assert git(env.fixture, "rev-parse", "main") == main_before  # a pull request, never the main branch
    assert ACCOUNT_TOKEN not in (root / ".git" / "config").read_text()


def test_disconnecting_forgets_the_account_and_withdraws_it_on_github(env: Env, gh: FakeGitHubWithSignIn) -> None:
    connect(env)
    assert env.client.delete("/api/github/account", headers=env.headers).status_code == 204
    assert env.get("/api/github/account").json()["connected"] is False
    assert gh.revoked == [True]


def test_without_setup_the_button_is_not_offered(env: Env) -> None:
    assert env.get("/api/github/account").json()["available"] is False
    r = env.get("/api/github/oauth/start")
    assert r.status_code == 400 and "not set up" in r.json()["error"]["message"]
