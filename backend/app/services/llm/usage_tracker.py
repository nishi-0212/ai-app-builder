"""Persists one usage row per provider request and answers budget queries."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select

from app.core.logging import redact
from app.database.connection import Database
from app.models.usage import UsageRecord
from app.services.llm.base_provider import hide_account_ids

logger = logging.getLogger(__name__)

TOO_BIG = ("too large", "too long", "context length", "context_length", "maximum context", "reduce the length",
           "too many tokens")
PLAIN_REASONS = {
    "quota_exhausted": "Its free requests for today (or this hour) are used up.",
    "rate_limited": "Too many requests in a short time; it asked us to slow down.",
    "server": "It was overloaded or had a problem on its side.",
    "timeout": "It took too long to answer.",
    "model_not_found": "It lists a model that it does not actually let this account use.",
    "invalid_response": "It sent back an empty or unusable answer.",
    "bad_request": "It refused the request as invalid.",
    "auth": "It refused our key (wrong, expired, or not allowed for this model).",
    "connection": "It could not be reached.",
}


def plain_reason(kind: str | None, message: str | None) -> str:
    """What went wrong, in plain words, from the error kind and the service's own message."""
    text = (message or "").lower()
    if "time limit" in text:
        return "Stopped because the whole request reached its time limit."
    if any(w in text for w in TOO_BIG):
        return "The request was too big for its free limit."
    return PLAIN_REASONS.get(kind or "", "Another error.")


def start_of_utc_day(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class UsageTracker:
    def __init__(self, db: Database):
        self._db = db

    def record(
        self,
        *,
        provider: str,
        model: str,
        status: str,
        user_id: int | None = None,
        project_id: int | None = None,
        purpose: str = "general",
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: int | None = None,
        error_kind: str | None = None,
        error_message: str | None = None,
    ) -> None:
        try:
            with self._db.session() as session:
                session.add(
                    UsageRecord(
                        user_id=user_id,
                        project_id=project_id,
                        provider=provider,
                        model=model,
                        purpose=purpose[:64],
                        status=status,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=latency_ms,
                        error_kind=error_kind,
                        error_message=(error_message or None) and error_message[:1000],
                    )
                )
        except Exception:  # usage tracking must never break the AI call itself
            logger.exception("Failed to record AI usage")

    def provider_requests_today(self, provider: str) -> int:
        with self._db.session() as session:
            return session.scalar(
                select(func.count(UsageRecord.id)).where(
                    UsageRecord.provider == provider, UsageRecord.created_at >= start_of_utc_day()
                )
            ) or 0

    def user_summary(self, user_id: int, days: int = 30) -> dict[str, Any]:
        today = start_of_utc_day()
        since = today - timedelta(days=days - 1)
        ok = case((UsageRecord.status == "success", 1), else_=0)
        with self._db.session() as session:
            rows = session.execute(
                select(
                    UsageRecord.provider,
                    func.count(UsageRecord.id),
                    func.sum(ok),
                    func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.output_tokens), 0),
                    func.sum(case((UsageRecord.created_at >= today, 1), else_=0)),
                )
                .where(UsageRecord.user_id == user_id, UsageRecord.created_at >= since)
                .group_by(UsageRecord.provider)
            ).all()
        problems = self.recent_problems(user_id, since)
        providers = [
            {
                "provider": provider,
                "requests": int(total or 0),
                "successful": int(success or 0),
                "failed": int((total or 0) - (success or 0)),
                "input_tokens": int(tin or 0),
                "output_tokens": int(tout or 0),
                "requests_today": int(today_count or 0),
                "problems": problems.get(provider, []),
            }
            for provider, total, success, tin, tout, today_count in rows
        ]
        return {
            "period_days": days,
            "since": since,
            "total_requests": sum(p["requests"] for p in providers),
            "requests_today": sum(p["requests_today"] for p in providers),
            "input_tokens": sum(p["input_tokens"] for p in providers),
            "output_tokens": sum(p["output_tokens"] for p in providers),
            "by_provider": providers,
        }

    def recent_problems(self, user_id: int, since: datetime, *,
                        per_provider: int = 4) -> dict[str, list[dict[str, Any]]]:
        """Per service: why its requests failed, grouped by plain reason, most frequent first, with the service's
        own latest message (keys, account and organization ids hidden)."""
        with self._db.session() as session:
            rows = session.execute(
                select(UsageRecord.provider, UsageRecord.model, UsageRecord.error_kind, UsageRecord.error_message,
                       UsageRecord.created_at)
                .where(UsageRecord.user_id == user_id, UsageRecord.created_at >= since,
                       UsageRecord.status != "success")
                .order_by(UsageRecord.created_at.desc())
                .limit(1000)
            ).all()
        groups: dict[str, dict[str, dict[str, Any]]] = {}
        for provider, model, kind, message, at in rows:  # newest first: the first one seen is the latest
            reason = plain_reason(kind, message)
            item = groups.setdefault(provider, {}).get(reason)
            if item is None:
                groups[provider][reason] = {
                    "reason": reason, "kind": kind, "count": 1, "model": model, "last_at": at,
                    "message": hide_account_ids(redact(message or ""))[:300] or None,
                }
            else:
                item["count"] += 1
        return {provider: sorted(by_reason.values(), key=lambda i: -i["count"])[:per_provider]
                for provider, by_reason in groups.items()}
