from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import UTCDateTime, enum_check, utcnow

if TYPE_CHECKING:
    from app.models.project import Project

EXECUTION_STATUSES = ("queued", "running", "succeeded", "failed", "timeout", "cancelled")
ACTIVE_EXECUTION_STATUSES = ("queued", "running")
EXECUTION_KINDS = ("run", "test", "install", "lint")
EXECUTION_BACKENDS = ("docker", "host")


class Execution(Base):
    """One controlled run of project code: install, run, test or lint."""

    __tablename__ = "executions"
    __table_args__ = (
        CheckConstraint(enum_check("status", EXECUTION_STATUSES), name="status_valid"),
        CheckConstraint(enum_check("kind", EXECUTION_KINDS), name="kind_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36))
    # Set when the run re-checks an applied modification (e.g. tests after an AI fix).
    modification_id: Mapped[int | None] = mapped_column(ForeignKey("modifications.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16), default="run", server_default="run", nullable=False)
    backend: Mapped[str | None] = mapped_column(String(16))
    # Folder of the project the command runs in ("" = project root).
    component: Mapped[str] = mapped_column(String(255), default="", server_default="", nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued", nullable=False)
    output: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # argv, limits, parsed test results, detected failures, ...
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.current_timestamp(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    project: Mapped[Project] = relationship(back_populates="executions")

    @property
    def phase(self) -> str | None:
        """What a run is doing now: "building" (before a production start) or "starting"/None."""
        return (self.details or {}).get("phase")
