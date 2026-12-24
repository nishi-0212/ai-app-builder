"""Sign-up confirmation and password reset by email (through Brevo).

MOCKED: Brevo's HTTP API (it records the emails). Real: the endpoints, tokens, database and the email content.
"""

from __future__ import annotations

import json
import re

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, register_and_login

BREVO_KEY = "xkeysib-" + "b" * 64
PASSWORD = "s3cure-passw0rd"


class FakeBrevo:
    def __init__(self, status: int = 201) -> None:
        self.sent: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.status = status

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(request.content))
        self.headers.append(request.headers)
        return httpx.Response(self.status, json={"messageId": "<1@brevo>"} if self.status < 300 else {"code": "x"})

    def link(self, index: int = -1) -> str:
        return re.search(r"https?://\S+", self.sent[index]["textContent"]).group(0)


def _client(tmp_path, brevo: FakeBrevo, **overrides) -> TestClient:
    settings = make_settings(tmp_path, brevo_api_key=BREVO_KEY, email_from_address="hello@example.com",
                             public_base_url="https://builder.example.com", **overrides)
    return TestClient(create_app(settings, email_transport=httpx.MockTransport(brevo.handle)))


def test_sign_up_sends_a_confirmation_email_and_sign_in_waits_for_it(tmp_path):
    brevo = FakeBrevo()
    with _client(tmp_path, brevo) as client:
        assert client.get("/api/users/auth-options").json() == {"email_verification": True, "password_reset": True,
                                                                    "storage_persistent": True}
        created = client.post("/api/users/register", json={"email": "Ana@Example.com", "password": PASSWORD})
        assert created.status_code == 201 and created.json()["email_verified"] is False
        mail = brevo.sent[0]
        assert mail["to"] == [{"email": "ana@example.com"}] and mail["sender"]["email"] == "hello@example.com"
        assert brevo.headers[0]["api-key"] == BREVO_KEY
        link = brevo.link()
        assert link.startswith("https://builder.example.com/verify-email?token=")

        blocked = client.post("/api/users/login", json={"email": "ana@example.com", "password": PASSWORD})
        assert blocked.status_code == 403 and blocked.json()["error"]["details"]["reason"] == "email_not_verified"

        confirmed = client.post("/api/users/verify-email", json={"token": link.split("token=")[1]})
        assert confirmed.status_code == 200 and confirmed.json()["user"]["email_verified"] is True
        assert client.post("/api/users/login", json={"email": "ana@example.com", "password": PASSWORD}).status_code == 200


def test_the_confirmation_email_can_be_sent_again_without_revealing_accounts(tmp_path):
    brevo = FakeBrevo()
    with _client(tmp_path, brevo) as client:
        client.post("/api/users/register", json={"email": "ana@example.com", "password": PASSWORD})
        again = client.post("/api/users/resend-verification", json={"email": "ana@example.com"})
        nobody = client.post("/api/users/resend-verification", json={"email": "nobody@example.com"})
        assert again.status_code == nobody.status_code == 202 and again.json() == nobody.json()
        assert len(brevo.sent) == 2


def test_a_bad_or_tampered_link_is_refused(tmp_path):
    brevo = FakeBrevo()
    with _client(tmp_path, brevo) as client:
        client.post("/api/users/register", json={"email": "ana@example.com", "password": PASSWORD})
        token = brevo.link().split("token=")[1]
        assert client.post("/api/users/verify-email", json={"token": token[:-3] + "abc"}).status_code == 401
        assert client.post("/api/users/verify-email", json={"token": "not-a-real-token-at-all"}).status_code == 401


def test_password_reset_by_email_works_once(tmp_path):
    brevo = FakeBrevo()
    with _client(tmp_path, brevo) as client:
        client.post("/api/users/register", json={"email": "ana@example.com", "password": PASSWORD})
        verify_token = brevo.link().split("token=")[1]
        assert client.post("/api/users/reset-password",
                           json={"token": verify_token, "new_password": "an0ther-passw0rd"}).status_code == 401

        assert client.post("/api/users/forgot-password", json={"email": "ana@example.com"}).status_code == 202
        assert client.post("/api/users/forgot-password", json={"email": "nobody@example.com"}).status_code == 202
        assert len(brevo.sent) == 2  # only the real account got an email
        link = brevo.link()
        assert link.startswith("https://builder.example.com/reset-password?token=")
        token = link.split("token=")[1]
        assert client.post("/api/users/reset-password", json={"token": token, "new_password": "an0ther-passw0rd"}).status_code == 204
        again = client.post("/api/users/reset-password", json={"token": token, "new_password": "th1rd-passw0rd!"})
        assert again.status_code == 401  # used once
        assert client.post("/api/users/login", json={"email": "ana@example.com", "password": PASSWORD}).status_code == 401
        signed_in = client.post("/api/users/login", json={"email": "ana@example.com", "password": "an0ther-passw0rd"})
        assert signed_in.status_code == 200  # the reset link also confirmed the email


def test_if_brevo_refuses_the_account_is_still_made_and_the_key_is_never_shown(tmp_path, caplog):
    brevo = FakeBrevo(status=401)
    with _client(tmp_path, brevo) as client:
        created = client.post("/api/users/register", json={"email": "ana@example.com", "password": PASSWORD})
        assert created.status_code == 201
    assert BREVO_KEY not in caplog.text and BREVO_KEY not in created.text


def test_without_email_set_up_sign_up_works_as_before(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as client:
        assert client.get("/api/users/auth-options").json() == {"email_verification": False, "password_reset": False,
                                                                    "storage_persistent": True}
        assert register_and_login(client)["Authorization"].startswith("Bearer ")
        assert client.post("/api/users/forgot-password", json={"email": "alice@example.com"}).status_code == 400
