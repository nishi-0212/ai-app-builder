"""SQLite-backed job metadata: status, progress, result and an append-only event log."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database.connection import Database
from app.models._common import utcnow
from app.models.jobs import FINISHED_JOB_STATUSES, Job, JobEvent

INTERRUPTED_MESSAGE = "Interrupted: the server stopped before this job finished"


class JobStore:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self, *, user_id: int, job_type: str, project_id: int | None = None, message: str = "Queued",
        session: Session | None = None,
    ) -> str:
        """Create a queued job. Pass the caller's ``session`` when it already holds a write
        transaction (SQLite allows one writer: a second connection would wait on the lock)."""
        if session is None:
            with self.db.session() as own:
                return self.create(user_id=user_id, job_type=job_type, project_id=project_id, message=message, session=own)
        job = Job(user_id=user_id, project_id=project_id, job_type=job_type, status="queued", message=message)
        session.add(job)
        session.flush()
        session.add(JobEvent(job_id=job.id, level="info", message=message, progress=0))
        return job.id

    def get(self, job_id: str) -> Job | None:
        with self.db.session() as session:
            return session.get(Job, job_id)

    def event(self, job_id: str, message: str, *, level: str = "info", progress: int | None = None) -> None:
        with self.db.session() as session:
            session.add(JobEvent(job_id=job_id, level=level, message=message[:4000], progress=progress))
            values: dict[str, Any] = {"message": message[:4000]}
            if progress is not None:
                values["progress"] = max(0, min(100, int(progress)))
            session.execute(update(Job).where(Job.id == job_id).values(**values))

    def mark_running(self, job_id: str) -> None:
        with self.db.session() as session:
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(status="running", started_at=utcnow(), attempts=Job.attempts + 1, message="Running")
            )
            session.add(JobEvent(job_id=job_id, level="info", message="Job started"))

    def finish(
        self,
        job_id: str,
        status: str,
        *,
        message: str,
        error: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        assert status in FINISHED_JOB_STATUSES
        level = {"succeeded": "info", "cancelled": "warning", "failed": "error"}[status]
        with self.db.session() as session:
            values: dict[str, Any] = {
                "status": status,
                "message": message[:4000],
                "error": (error or None) and error[:8000],
                "completed_at": utcnow(),
            }
            if status == "succeeded":
                values["progress"] = 100
            if result is not None:
                values["result"] = result
            session.execute(update(Job).where(Job.id == job_id).values(**values))
            session.add(JobEvent(job_id=job_id, level=level, message=message[:4000]))

    def request_cancel(self, job_id: str) -> None:
        with self.db.session() as session:
            session.execute(update(Job).where(Job.id == job_id).values(cancel_requested=True))
            session.add(JobEvent(job_id=job_id, level="warning", message="Cancellation requested"))

    def cancel_requested(self, job_id: str) -> bool:
        with self.db.session() as session:
            return bool(session.scalar(select(Job.cancel_requested).where(Job.id == job_id)))

    def events_after(self, job_id: str, after_id: int, limit: int = 200) -> list[JobEvent]:
        with self.db.session() as session:
            return list(
                session.scalars(
                    select(JobEvent)
                    .where(JobEvent.job_id == job_id, JobEvent.id > after_id)
                    .order_by(JobEvent.id)
                    .limit(limit)
                )
            )

    def active_job_for_project(self, project_id: int) -> str | None:
        with self.db.session() as session:
            return session.scalar(
                select(Job.id)
                .where(Job.project_id == project_id, Job.status.in_(("queued", "running")))
                .order_by(Job.created_at.desc())
                .limit(1)
            )

    def recover_interrupted(self) -> int:
        """Jobs left queued/running by a previous process can never finish: mark them failed."""
        with self.db.session() as session:
            ids = list(session.scalars(select(Job.id).where(Job.status.in_(("queued", "running")))))
            for job_id in ids:
                session.add(JobEvent(job_id=job_id, level="error", message=INTERRUPTED_MESSAGE))
            if ids:
                session.execute(
                    update(Job)
                    .where(Job.id.in_(ids))
                    .values(status="failed", error=INTERRUPTED_MESSAGE, message=INTERRUPTED_MESSAGE, completed_at=utcnow())
                )
            return len(ids)
