"""Fit modification requests into free-tier request-size limits.

Free tiers limit how large one request may be (e.g. Groq: about 8,000 tokens per minute
counting the prompt, so a 10,000-token planning prompt is always refused), while other
providers accept far more context. Requests therefore start with the configured context
budget; when *every* provider refused and at least one said the request was too large,
the same request is rebuilt with half the context, at most ``SHRINK_ROUNDS`` times and
never below ``MIN_CONTEXT_CHARS``. Any other failure (quota, outage, auth) is raised at
once: a smaller request would not help, and nothing is retried indefinitely.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.core.exceptions import AIUnavailableError

SHRINK_ROUNDS = 2
MIN_CONTEXT_CHARS = 2_000

TOO_LARGE_MARKERS = (
    "too large", "too long", "context length", "context_length", "maximum context", "context window",
    "reduce the length", "too many tokens", "tokens per minute", "exceeds the limit", "input token count",
    "maximum number of tokens",
)

T = TypeVar("T")


def too_large(exc: AIUnavailableError) -> bool:
    """True if at least one provider refused the request because of its size."""
    attempts = (exc.details or {}).get("attempts") or []
    for attempt in attempts:
        message = str(attempt.get("message") or "").lower()
        if attempt.get("error_kind") in ("bad_request", "rate_limited") and any(m in message for m in TOO_LARGE_MARKERS):
            return True
    return False


async def with_shrinking_context(
    call: Callable[[int], Awaitable[T]],
    context_chars: int,
    *,
    on_shrink: Callable[[int], None] | None = None,
) -> T:
    """Run ``call(budget)``; on a too-large refusal by all providers, retry with half the budget."""
    budget = context_chars
    for round_ in range(SHRINK_ROUNDS + 1):
        try:
            return await call(budget)
        except AIUnavailableError as exc:
            smaller = budget // 2
            if round_ == SHRINK_ROUNDS or smaller < MIN_CONTEXT_CHARS or not too_large(exc):
                raise
            budget = smaller
            if on_shrink is not None:
                on_shrink(budget)
    raise AssertionError("unreachable")  # pragma: no cover
