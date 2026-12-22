from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import TimestampMixin, UTCDateTime, enum_check

if TYPE_CHECKING:
    from app.models.project import Project

# drafting  -> the background job is retrieving context / planning / writing edits / validating
# pending   -> proposal ready, waiting for the user's approval (nothing written to the project yet)
# applying  -> approved; files are being written and committed
# applied   -> written and committed locally (never pushed)
# rejected  -> the user declined the proposal
# reverted  -> an applied modification was rolled back (new local commit)
# failed / cancelled
APPROVAL_STATUSES = ("drafting", "pending", "applying", "applied", "rejected", "reverted", "failed", "cancelled")
ACTIVE_MODIFICATION_STATUSES = ("drafting",)
MOD_EXECUTION_STATUSES = ("not_run", "running", "passed", "failed")
MODIFICATION_STAGES = ("queued", "preparing", "retrieving", "planning", "editing", "validating", "correcting",
                       "diffing", "done")


class Modification(TimestampMixin, Base):
    __tablename__ = "modifications"
    __table_args__ = (
        CheckConstraint(enum_check("approval_status", APPROVAL_STATUSES), name="approval_status_valid"),
        CheckConstraint(enum_check("execution_status", MOD_EXECUTION_STATUSES), name="execution_status_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(36))
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    stage: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued", nullable=False)
    # Ranked files the retriever chose, with reasons.
    context: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    summary: Mapped[str | None] = mapped_column(Text)
    # Per file: action, base sha256 + content, new content + sha256, diff, stats, flags.
    proposal: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    warnings: Mapped[list[str] | None] = mapped_column(JSON)
    changed_files: Mapped[list[str] | None] = mapped_column(JSON)
    diff: Mapped[str | None] = mapped_column(Text)
    approval_status: Mapped[str] = mapped_column(
        String(16), default="drafting", server_default="drafting", nullable=False
    )
    execution_status: Mapped[str] = mapped_column(
        String(16), default="not_run", server_default="not_run", nullable=False
    )
    branch: Mapped[str | None] = mapped_column(String(255))
    base_commit: Mapped[str | None] = mapped_column(String(64))        # HEAD when the proposal was made
    checkpoint_commit: Mapped[str | None] = mapped_column(String(64))  # HEAD right before applying
    applied_commit: Mapped[str | None] = mapped_column(String(64))     # the local commit with the change
    revert_commit: Mapped[str | None] = mapped_column(String(64))      # the local commit undoing it
    correction_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    ai_requests: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reverted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    project: Mapped[Project] = relationship(back_populates="modifications")
