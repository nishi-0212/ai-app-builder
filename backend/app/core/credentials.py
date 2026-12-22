"""Encryption of stored credentials (GitHub tokens).

Tokens are never stored in plaintext. When a user chooses to save a token it is
encrypted with Fernet (AES-128-CBC + HMAC-SHA256) using ``CREDENTIAL_ENCRYPTION_KEY``.
In development a key is generated once into ``data/.credential_key``; production
requires the environment variable so the key never sits next to the database.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings


class CredentialError(Exception):
    pass


def resolve_credential_key(settings: Settings) -> bytes:
    if settings.credential_encryption_key is not None:
        key = settings.credential_encryption_key.get_secret_value().encode()
        if not _is_fernet_key(key) and len(key) >= 32:
            # A long random secret that is not in Fernet's format (for example one a hosting platform
            # generated): derive the Fernet key from it. Short or empty values still fail below.
            key = base64.urlsafe_b64encode(hashlib.sha256(key).digest())
    elif settings.environment == "production":
        raise RuntimeError("CREDENTIAL_ENCRYPTION_KEY must be set in production")
    else:
        path = Path(settings.data_dir) / ".credential_key"
        if path.exists():
            key = path.read_bytes().strip()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            key = Fernet.generate_key()
            path.write_bytes(key)
    try:
        Fernet(key)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key "
            "(generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\")"
        ) from exc
    return key


def _is_fernet_key(key: bytes) -> bool:
    try:
        Fernet(key)
        return True
    except (ValueError, TypeError):
        return False


class TokenCipher:
    def __init__(self, key: bytes):
        self._fernet = Fernet(key)

    def encrypt(self, token: str) -> str:
        return self._fernet.encrypt(token.encode("utf-8")).decode("ascii")

    def decrypt(self, encrypted: str) -> str:
        try:
            return self._fernet.decrypt(encrypted.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise CredentialError("The saved token cannot be decrypted (was the encryption key changed?)") from exc
