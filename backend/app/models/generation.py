from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import TimestampMixin, UTCDateTime, enum_check

if TYPE_CHECKING:
    from app.models.project import Project

# Lifecycle of one prompt-to-application run.
GENERATION_STATUSES = (
    "queued",
    "analyzing",
    "needs_clarification",
    "planning",
    "generating",
    "validating",
    "correcting",
    "succeeded",  # files written AND static validation passed
    "validation_failed",  # files written, but errors remain after the correction budget
    "failed",  # a stage could not complete (e.g. AI unavailable); resumable
    "cancelled",
)
ACTIVE_GENERATION_STATUSES = ("queued", "analyzing", "planning", "generating", "validating", "correcting")


class Generation(TimestampMixin, Base):
    """Everything a generation run produced, stage by stage.

    Each stage's output is persisted as soon as it exists, so a failed or
    cancelled run can resume from where it stopped instead of re-spending
    free-tier AI requests.
    """

    __tablename__ = "generations"
    __table_args__ = (
        CheckConstraint(enum_check("status", GENERATION_STATUSES), name="status_valid"),
        Index("ix_generations_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(36))  # most recent job that worked on it
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued", nullable=False)
    stage: Mapped[str | None] = mapped_column(String(32))
    # Routing options chosen at request time: provider, model, local_only, clarification_mode.
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    requirements: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    clarifications: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    architecture: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Per-file state: path, status, bytes, sha256, provider, model, attempts.
    files: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    warnings: Mapped[list[str] | None] = mapped_column(JSON)
    correction_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    run_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    ai_requests: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    project: Mapped[Project] = relationship(back_populates="generations")
