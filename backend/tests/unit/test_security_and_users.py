from __future__ import annotations

import logging
import time

import jwt
import pytest

from app.core.exceptions import AuthenticationError, RateLimitExceededError
from app.core.logging import RedactingFilter, redact
from app.core.security import (
    SlidingWindowRateLimiter,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models.user import User
from tests.conftest import FAKE_GEMINI_KEY, make_settings, register_and_login


# ---- password hashing / tokens -----------------------------------------------------


def test_password_hash_roundtrip():
    stored = hash_password("correct horse 1")
    assert stored.startswith("scrypt$") and "correct" not in stored
    assert verify_password("correct horse 1", stored)
    assert not verify_password("wrong", stored)
    assert hash_password("same") != hash_password("same")  # salted
    assert not verify_password("x", "garbage")


def test_token_roundtrip_and_tampering(settings):
    token, expires = create_access_token(42, "secret-a" * 5, settings)
    assert expires == settings.access_token_expire_minutes * 60
    assert decode_access_token(token, "secret-a" * 5, settings) == 42
    with pytest.raises(AuthenticationError):
        decode_access_token(token, "other-secret" * 4, settings)
    with pytest.raises(AuthenticationError):
        decode_access_token(token[:-2] + "xx", "secret-a" * 5, settings)


def test_expired_token_rejected(settings):
    expired = jwt.encode({"sub": "1", "type": "access", "iat": int(time.time()) - 100, "exp": int(time.time()) - 10},
                         "k" * 40, algorithm="HS256")
    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(expired, "k" * 40, settings)


def test_rate_limiter():
    limiter = SlidingWindowRateLimiter()
    for _ in range(3):
        limiter.hit("k", 3)
    with pytest.raises(RateLimitExceededError):
        limiter.hit("k", 3)
    limiter.hit("other", 3)  # independent keys


# ---- log redaction -----------------------------------------------------------------------


def test_redaction_masks_keys_and_tokens():
    text = f"key={FAKE_GEMINI_KEY} auth Bearer abcdefghijklmnopqrstuvwxyz gsk_{'a' * 30}"
    cleaned = redact(text)
    assert FAKE_GEMINI_KEY not in cleaned and "abcdefghijklmnop" not in cleaned and "gsk_aaaa" not in cleaned


def test_logging_filter_redacts_configured_secret(caplog):
    flt = RedactingFilter(["my-super-secret-value"])
    logger = logging.getLogger("redaction-test")
    logger.addFilter(flt)
    with caplog.at_level(logging.INFO, logger="redaction-test"):
        logger.info("calling with %s", "my-super-secret-value")
    assert "my-super-secret-value" not in caplog.text
    assert "REDACTED" in caplog.text


# ---- user API ------------------------------------------------------------------------------


def test_register_login_me(client):
    headers = register_and_login(client, "Bob@Example.com", "an0ther-good-pass")
    me = client.get("/api/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "bob@example.com"  # normalised
    assert "password_hash" not in me.json()


def test_register_duplicate_and_validation(client):
    register_and_login(client, "dup@example.com", "s3cure-passw0rd")
    again = client.post("/api/users/register", json={"email": "DUP@example.com", "password": "s3cure-passw0rd"})
    assert again.status_code == 409
    weak = client.post("/api/users/register", json={"email": "w@example.com", "password": "short"})
    assert weak.status_code == 400
    letters = client.post("/api/users/register", json={"email": "w@example.com", "password": "onlyletterspassword"})
    assert letters.status_code == 400
    bad_email = client.post("/api/users/register", json={"email": "not-an-email", "password": "s3cure-passw0rd"})
    assert bad_email.status_code == 422
    assert bad_email.json()["error"]["code"] == "validation_error"


def test_login_failures(client):
    register_and_login(client, "carol@example.com", "s3cure-passw0rd")
    wrong = client.post("/api/users/login", json={"email": "carol@example.com", "password": "wrong-passw0rd"})
    assert wrong.status_code == 401
    unknown = client.post("/api/users/login", json={"email": "nobody@example.com", "password": "wrong-passw0rd"})
    assert unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]  # no account enumeration


def test_protected_endpoints_require_auth(client):
    assert client.get("/api/users/me").status_code == 401
    assert client.get("/api/users/me", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert client.get("/api/users/usage").status_code == 401
    assert client.post("/api/ai/models/select", json={"provider": "groq", "model": "x"}).status_code == 401
    assert client.post("/api/ai/test", json={"prompt": "hi"}).status_code == 401


def test_disabled_user_blocked(client):
    headers = register_and_login(client, "dave@example.com", "s3cure-passw0rd")
    with client.app.state.db.session() as s:
        user = s.query(User).filter_by(email="dave@example.com").one()
        user.status = "disabled"
    assert client.get("/api/users/me", headers=headers).status_code == 403
    login = client.post("/api/users/login", json={"email": "dave@example.com", "password": "s3cure-passw0rd"})
    assert login.status_code == 403


def test_login_rate_limited(tmp_path, fake_ai):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(make_settings(tmp_path, auth_rate_limit_per_minute=3), ai_transport=fake_ai.transport())
    with TestClient(app) as c:
        codes = [c.post("/api/users/login", json={"email": "x@example.com", "password": "nope-nope1"}).status_code
                 for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_usage_endpoint_shape(client, auth_headers):
    body = client.get("/api/users/usage", headers=auth_headers).json()
    assert body["total_requests"] == 0
    assert body["limits"]["projects"] == {"limit": 5, "used": 0, "remaining": 5}
    assert body["limits"]["generations_today"]["limit"] == 2
    assert body["limits"]["modifications_today"]["limit"] == 15


def test_demo_session_only_when_enabled_and_local(tmp_path, fake_ai):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(make_settings(tmp_path / "off"), ai_transport=fake_ai.transport())) as c:
        assert c.post("/api/users/demo-session").status_code == 404  # off by default

    app = create_app(make_settings(tmp_path / "on", demo_auto_login=True), ai_transport=fake_ai.transport())
    with TestClient(app) as c:
        first = c.post("/api/users/demo-session")
        assert first.status_code == 200, first.text
        token = first.json()["access_token"]
        me = c.get("/api/users/me", headers={"Authorization": f"Bearer {token}"}).json()
        assert me["email"] == "demo@local.test"
        again = c.post("/api/users/demo-session").json()
        assert again["user"]["id"] == me["id"]  # the same demo user every time
    with TestClient(app, client=("192.168.1.20", 5000)) as c:
        assert c.post("/api/users/demo-session").status_code == 403  # not from another machine


def test_change_password(client, auth_headers):
    url = "/api/users/me/password"
    old, new = "s3cure-passw0rd", "brand-new-pass-1"
    assert client.post(url, json={"current_password": "nope", "new_password": new}, headers=auth_headers).status_code == 401
    assert client.post(url, json={"current_password": old, "new_password": "short"}, headers=auth_headers).status_code == 400
    assert client.post(url, json={"current_password": old, "new_password": old}, headers=auth_headers).status_code == 400
    ok = client.post(url, json={"current_password": old, "new_password": new}, headers=auth_headers)
    assert ok.status_code == 204, ok.text

    def login(pw):
        return client.post("/api/users/login", json={"email": "alice@example.com", "password": pw}).status_code

    assert login(old) == 401 and login(new) == 200
    assert client.post(url, json={"current_password": new, "new_password": "another-pass-2"}).status_code == 401
