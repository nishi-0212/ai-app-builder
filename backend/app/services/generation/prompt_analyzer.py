"""Stage 0: validate and normalise the user's prompt before any AI request is spent on it."""

from __future__ import annotations

import re
import unicodedata

from app.core.config import Settings
from app.core.exceptions import BadRequestError

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize_prompt(raw: str, settings: Settings) -> str:
    """Return a clean prompt or raise ``BadRequestError`` with a user-facing reason."""
    if not isinstance(raw, str):
        raise BadRequestError("The prompt must be text")
    text = unicodedata.normalize("NFC", raw)
    text = _CONTROL.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(" ".join(line.split()) for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < settings.generation_min_prompt_chars:
        raise BadRequestError(
            f"Please describe the application in at least {settings.generation_min_prompt_chars} characters"
        )
    if len(text) > settings.generation_max_prompt_chars:
        raise BadRequestError(
            f"The prompt is too long ({len(text)} characters; the limit is {settings.generation_max_prompt_chars})"
        )
    if len(re.findall(r"[A-Za-z]{2,}", text)) < 3:
        raise BadRequestError("The prompt must describe the application in words")
    return text
