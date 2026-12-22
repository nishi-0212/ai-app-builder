"""Persists one usage row per provider request and answers budget queries."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select

from app.database.connection import Database
from app.models.usage import UsageRecord

logger = logging.getLogger(__name__)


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
        providers = [
            {
                "provider": provider,
                "requests": int(total or 0),
                "successful": int(success or 0),
                "failed": int((total or 0) - (success or 0)),
                "input_tokens": int(tin or 0),
                "output_tokens": int(tout or 0),
                "requests_today": int(today_count or 0),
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
