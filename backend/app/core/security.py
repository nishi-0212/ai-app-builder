"""Password hashing, JWT access tokens and a small in-memory rate limiter.

Password hashing uses the standard library's scrypt (memory-hard KDF), which
avoids a native dependency while remaining a recommended password hash.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt

from app.core.config import Settings
from app.core.exceptions import AuthenticationError, RateLimitExceededError

# ---- password hashing --------------------------------------------------------

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, n, r, p, salt, expected = stored.split("$")
        if algorithm != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=_b64d(salt), n=int(n), r=int(r), p=int(p), dklen=len(_b64d(expected))
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, _b64d(expected))


# ---- JWT -----------------------------------------------------------------------


def resolve_jwt_secret(settings: Settings) -> str:
    """Return the JWT secret; in development, create and persist one if absent."""
    if settings.jwt_secret_key is not None:
        return settings.jwt_secret_key.get_secret_value()
    if settings.environment == "production":
        raise RuntimeError("JWT_SECRET_KEY must be set in production")
    path = Path(settings.data_dir) / ".jwt_secret"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    path.write_text(value, encoding="utf-8")
    return value


def create_access_token(user_id: int, secret: str, settings: Settings) -> tuple[str, int]:
    expires_in = settings.access_token_expire_minutes * 60
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "type": "access", "iat": now, "exp": now + timedelta(seconds=expires_in)}
    return jwt.encode(payload, secret, algorithm=settings.jwt_algorithm), expires_in


def decode_access_token(token: str, secret: str, settings: Settings) -> int:
    try:
        payload = jwt.decode(
            token, secret, algorithms=[settings.jwt_algorithm], options={"require": ["exp", "sub", "iat"]}
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token expired") from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid token") from exc
    if payload.get("type") != "access":
        raise AuthenticationError("Invalid token type")
    try:
        return int(payload["sub"])
    except (TypeError, ValueError) as exc:
        raise AuthenticationError("Invalid token subject") from exc


def password_stamp(password_hash: str) -> str:
    """Changes whenever the password changes, so a reset link works only once."""
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def create_link_token(user_id: int, purpose: str, secret: str, settings: Settings, minutes: int,
                      **claims: str) -> str:
    """A signed, expiring token for an email link ("verify_email" or "reset_password")."""
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "type": purpose, "iat": now, "exp": now + timedelta(minutes=minutes), **claims}
    return jwt.encode(payload, secret, algorithm=settings.jwt_algorithm)


def decode_link_token(token: str, purpose: str, secret: str, settings: Settings) -> dict:
    try:
        payload = jwt.decode(token, secret, algorithms=[settings.jwt_algorithm],
                             options={"require": ["exp", "sub", "iat"]})
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("This link has expired. Ask for a new one.") from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationError("This link is not valid. Ask for a new one.") from exc
    if payload.get("type") != purpose:
        raise AuthenticationError("This link is not valid. Ask for a new one.")
    return payload


# ---- rate limiting -----------------------------------------------------------------


class SlidingWindowRateLimiter:
    """Per-key sliding-window limiter (single process; fine for local use)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: float = 60.0) -> None:
        if limit <= 0:
            return
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, int(window_seconds - (now - hits[0])) + 1)
                raise RateLimitExceededError(
                    "Too many requests, try again later",
                    details={"retry_after_seconds": retry_after},
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
