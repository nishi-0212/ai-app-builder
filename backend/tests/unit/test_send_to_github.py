"""Send to GitHub: applied changes go to a NEW branch with a pull request, only on the user's click; the preview link
comes from what the hosting service (Render, Vercel, Netlify) reported to GitHub.

Real git pushes into a local fixture repository standing in for github.com (as in test_github_connect); the GitHub
REST API is a fake. No network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.services.github.change_sender import ChangeSender, safe_url
from app.services.github.repository_manager import GitOperationError
from tests.unit.test_github_connect import TOKEN, Env, commit_files, env, fixture_repo, git  # noqa: F401 (fixtures)


class FakeGitHub:
    """Enough of GitHub's REST API for pull requests and deployments."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.pr_state = {"state": "open", "merged": False}
        self.deployments: list[dict] = []
        self.statuses: dict[int, list[dict]] = {}
        self.comments: list[dict] = []
        self.pull_status = 201
        self.next_number = 7

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        self.calls.append((method, path, body))
        if path == "/repos/acme/shop":
            return httpx.Response(200, json={"private": False, "default_branch": "main", "size": 12})
        if method == "POST" and path == "/repos/acme/shop/pulls":
            if self.pull_status != 201:
                return httpx.Response(self.pull_status, json={"message": "Resource not accessible by integration"})
            number, self.next_number = self.next_number, self.next_number + 1
            return httpx.Response(201, json={"number": number, "html_url": f"https://github.com/acme/shop/pull/{number}"})
        if method == "GET" and path.startswith("/repos/acme/shop/pulls/"):
            return httpx.Response(200, json={**self.pr_state, "head": {"sha": "abc123"}})
        if path == "/repos/acme/shop/deployments":
            return httpx.Response(200, json=self.deployments)
        if path.startswith("/repos/acme/shop/deployments/") and path.endswith("/statuses"):
            return httpx.Response(200, json=self.statuses.get(int(path.split("/")[-2]), []))
        if path.endswith("/comments"):
            return httpx.Response(200, json=self.comments)
        return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture
def gh(env: Env) -> FakeGitHub:
    fake = FakeGitHub()
    env.client.app.state.github.api.transport = httpx.MockTransport(fake.handle)
    return fake


def imported(env: Env) -> tuple[int, Path]:
    out, job = env.connect_and_wait()
    assert job["status"] == "succeeded", job
    return out["project"]["id"], Path(out["project"]["path"])


def send(env: Env, pid: int, expect: int = 200, **body: Any) -> dict:
    r = env.client.post(f"/api/github/{pid}/send", json=body, headers=env.headers)
    assert r.status_code == expect, r.text
    return r.json()


def branches(repo: Path) -> list[str]:
    return git(repo, "branch", "--format=%(refname:short)").split()


def test_nothing_is_sent_without_confirmation_a_token_and_an_applied_change(env: Env, gh: FakeGitHub) -> None:
    pid, root = imported(env)
    assert send(env, pid, 400, token=TOKEN)["error"]["message"].startswith("Sending changes to GitHub needs your confirmation")
    assert send(env, pid, 400, confirm=True)["error"]["details"]["reason"] == "token_needed"
    assert send(env, pid, 400, confirm=True, token=TOKEN)["error"]["details"]["reason"] == "nothing_to_send"
    status = env.get(f"/api/github/{pid}/send").json()
    assert status == {"changes": [], "token_saved": False, "account_connected": False, "account_login": None,
                      "connect_available": False, "can_send": False, "reason": "nothing_to_send", "pull_request": None}
    assert branches(env.fixture) == ["feature", "main"]  # GitHub's copy got nothing
    assert not [c for c in gh.calls if c[0] == "POST"]


def test_applied_changes_go_to_a_new_branch_with_a_pull_request(env: Env, gh: FakeGitHub) -> None:
    pid, root = imported(env)
    main_before = git(env.fixture, "rev-parse", "main")
    commit_files(root, {"backend/app/dark.py": "DARK = True\n"}, "AI modification #1: Add a dark mode")
    status = env.get(f"/api/github/{pid}/send").json()
    assert status["can_send"] and status["changes"] == ["AI modification #1: Add a dark mode"]

    out = send(env, pid, confirm=True, token=TOKEN, save_token=True)
    assert out["number"] == 7 and out["url"] == "https://github.com/acme/shop/pull/7" and not out["updated"]
    branch = out["branch"]
    assert branch.startswith("ai-app-builder/changes-") and branch in branches(env.fixture)
    assert git(env.fixture, "rev-parse", branch) == git(root, "rev-parse", "HEAD") == out["commit"]
    assert git(env.fixture, "rev-parse", "main") == main_before  # the imported branch is never changed
    pr = [body for method, path, body in gh.calls if method == "POST"][0]
    assert pr["head"] == branch and pr["base"] == "main"
    assert pr["title"] == "Add a dark mode [render preview]"  # Render makes previews for this tag by default
    assert "AI modification #1: Add a dark mode" in pr["body"]
    # the token was used for this push only: not in the copy's settings, and pushing stays switched off there
    config = (root / ".git" / "config").read_text()
    assert TOKEN not in config and "no-push://" in config
    assert env.get(f"/api/github/{pid}/status").json()["repository"]["token_saved"] is True

    # More changes while the pull request is open: they go to the same branch, no second pull request.
    commit_files(root, {"backend/app/dark.py": "DARK = False\n"}, "AI modification #2: Default to light")
    again = send(env, pid, confirm=True)  # uses the saved token
    assert again["updated"] and again["branch"] == branch and again["number"] == 7 and again["commits"] == 2
    assert git(env.fixture, "rev-parse", branch) == git(root, "rev-parse", "HEAD")
    assert len([c for c in gh.calls if c[0] == "POST"]) == 1

    # Once that pull request is merged, the next send opens a new one.
    gh.pr_state = {"state": "closed", "merged": True}
    commit_files(root, {"README.md": "# Shop\n"}, "AI modification #3: Shorter README")
    third = send(env, pid, confirm=True)
    assert not third["updated"] and third["number"] == 8


def test_a_token_without_pull_request_rights_still_leaves_the_branch(env: Env, gh: FakeGitHub) -> None:
    pid, root = imported(env)
    commit_files(root, {"x.py": "X = 1\n"}, "AI modification #1: Add x")
    gh.pull_status = 403
    error = send(env, pid, 409, confirm=True, token=TOKEN)["error"]
    assert error["details"]["reason"] == "pull_request_failed"
    assert error["details"]["branch"] in branches(env.fixture)
    assert "You can open it on GitHub yourself" in error["message"] and "HTTP" not in error["message"]


def test_the_preview_link_comes_from_the_hosting_service(env: Env, gh: FakeGitHub) -> None:
    pid, root = imported(env)
    assert env.get(f"/api/github/{pid}/preview").json()["state"] == "none"
    commit_files(root, {"x.py": "X = 1\n"}, "AI modification #1: Add x")
    send(env, pid, confirm=True, token=TOKEN)

    waiting = env.get(f"/api/github/{pid}/preview").json()
    assert waiting["state"] == "waiting" and "Pull Request Previews" in waiting["message"]
    assert waiting["pull_request"]["number"] == 7

    gh.deployments = [{"id": 11, "environment": "codedocs-pr-7"}]
    gh.statuses = {11: [{"state": "in_progress"}]}
    assert env.get(f"/api/github/{pid}/preview").json()["state"] == "building"

    gh.statuses = {11: [{"state": "success", "environment_url": "javascript:alert(1)", "target_url": "http://x.example"}]}
    assert env.get(f"/api/github/{pid}/preview").json()["preview_url"] is None  # unsafe links are never shown

    gh.statuses = {11: [{"state": "success", "environment_url": "https://codedocs-pr-7.onrender.com"}]}
    ready = env.get(f"/api/github/{pid}/preview").json()
    assert ready["state"] == "ready" and ready["preview_url"] == "https://codedocs-pr-7.onrender.com"
    assert ready["message"] is None

    gh.statuses = {11: [{"state": "failure"}]}
    assert env.get(f"/api/github/{pid}/preview").json()["state"] == "failed"


def test_a_preview_link_in_a_bot_comment_is_used_but_not_one_from_a_person(env: Env, gh: FakeGitHub) -> None:
    pid, root = imported(env)
    commit_files(root, {"x.py": "X = 1\n"}, "AI modification #1: Add x")
    send(env, pid, confirm=True, token=TOKEN)
    gh.comments = [{"user": {"type": "User"}, "body": "try https://evil-pr-7.onrender.com"}]
    assert env.get(f"/api/github/{pid}/preview").json()["state"] == "waiting"
    gh.comments.append({"user": {"type": "Bot"}, "body": "Preview is live at https://shop-pr-7.onrender.com."})
    ready = env.get(f"/api/github/{pid}/preview").json()
    assert ready["state"] == "ready" and ready["preview_url"] == "https://shop-pr-7.onrender.com"


def test_refusals_and_links_in_plain_words() -> None:
    refused = ChangeSender._push_refused(GitOperationError("Access denied", "auth"))
    assert refused.details == {"reason": "token_cannot_write"} and "can't change this repository" in refused.message
    assert safe_url("https://a.onrender.com/x") == "https://a.onrender.com/x"
    for bad in ("http://a.onrender.com", "javascript:alert(1)", "https://user:pw@a.onrender.com", None, 5):
        assert safe_url(bad) is None


def test_other_people_cannot_send_or_see_previews(env: Env, gh: FakeGitHub) -> None:
    from tests.conftest import register_and_login

    pid, _root = imported(env)
    other = register_and_login(env.client, "bob@example.com", "another-passw0rd")
    for method, path in (("get", "send"), ("post", "send"), ("get", "preview")):
        r = getattr(env.client, method)(f"/api/github/{pid}/{path}", headers=other,
                                        **({"json": {"confirm": True, "token": TOKEN}} if method == "post" else {}))
        assert r.status_code == 404, (path, r.text)
