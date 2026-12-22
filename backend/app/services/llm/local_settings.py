"""Addresses of the AI on the user's own computer (Ollama, and an OpenAI-compatible server such as LM Studio).

They can be changed from Settings only where ``settings.local_ai_settings_editable`` (by default: not in production).
An address must point at this computer or the local network (loopback, private ranges, ``localhost``, ``*.local``,
``host.docker.internal``): never at an internet address, and never at link-local ranges such as cloud metadata
services. Changes are kept in ``<data_dir>/local_ai.json`` and apply to this installation.
"""

from __future__ import annotations

import ipaddress
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings
from app.core.exceptions import BadRequestError

logger = logging.getLogger(__name__)

FIELDS = {"ollama_url": "ollama_base_url", "localai_url": "localai_base_url"}
LOCAL_NAMES = {"localhost", "host.docker.internal"}


def _file(settings: Settings) -> Path:
    return Path(settings.data_dir) / "local_ai.json"


def check_local_url(url: str) -> str:
    url = url.strip()
    if len(url) > 200:
        raise BadRequestError("The address is too long")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise BadRequestError("That is not a valid address") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BadRequestError("The address must start with http:// or https://, e.g. http://localhost:11434")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise BadRequestError("The address may not contain a user name, password, ? or #")
    host = parts.hostname.lower()
    allowed = host in LOCAL_NAMES or host.endswith(".local")
    if not allowed:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        allowed = ip is not None and (ip.is_loopback or ip.is_private) and not ip.is_link_local
    if not allowed:
        raise BadRequestError("The address must be on this computer or your local network "
                              "(for example http://localhost:11434 or http://192.168.1.20:1234/v1)")
    del port
    return url.rstrip("/")


def load(settings: Settings) -> None:
    """Apply saved addresses at startup (only where they may be edited)."""
    if not settings.local_ai_settings_editable:
        return
    path = _file(settings)
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        logger.warning("Ignoring an unreadable %s", path)
        return
    for key, attr in FIELDS.items():
        value = saved.get(key)
        if isinstance(value, str):
            try:
                setattr(settings, attr, check_local_url(value))
            except BadRequestError:
                logger.warning("Ignoring a saved %s that is not a local address", key)


def current(settings: Settings) -> dict[str, Any]:
    editable = settings.local_ai_settings_editable
    return {
        "editable": editable,
        "reason": None if editable else (
            "This copy of the app runs on a server on the internet, so it can't reach an AI on your computer. "
            "To use your own AI, run the app on your computer."),
        "ollama_url": settings.ollama_base_url if editable else None,
        "localai_url": settings.localai_base_url if editable else None,
        "ollama_enabled": settings.ollama_enabled,
        "localai_enabled": settings.localai_enabled,
    }


def update(settings: Settings, values: dict[str, str | None]) -> list[str]:
    """Check and save new addresses. Returns the provider names whose address changed."""
    if not settings.local_ai_settings_editable:
        raise BadRequestError("The addresses of the AI on your computer can't be changed on this server")
    changes: dict[str, str] = {}
    for key, value in values.items():
        if key in FIELDS and value is not None:
            changes[key] = check_local_url(value)
    if not changes:
        return []
    path = _file(settings)
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        saved = {}
    saved.update(changes)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    changed = []
    for key, url in changes.items():
        attr = FIELDS[key]
        if getattr(settings, attr) != url:
            setattr(settings, attr, url)
            changed.append("ollama" if key == "ollama_url" else "localai")
    return changed
