"""Background job status, cancellation and live progress (Server-Sent Events)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep
from app.core.exceptions import ConflictError, NotFoundError
from app.models.generation import ACTIVE_GENERATION_STATUSES, Generation
from app.models.execution import ACTIVE_EXECUTION_STATUSES, Execution
from app.models.jobs import Job
from app.schemas.jobs import JobEventOut, JobOut

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

STREAM_MAX_SECONDS = 3600
HEARTBEAT_SECONDS = 15


def _owned_job(session, user, job_id: str) -> Job:
    job = session.get(Job, job_id)
    if job is None or job.user_id != user.id:
        raise NotFoundError("Job not found")
    return job


def _out(request: Request, job: Job) -> JobOut:
    out = JobOut.model_validate(job)
    if job.status == "queued":
        state = request.app.state
        for runner in (state.runner, state.execution_runner, state.app_runner):
            position = runner.queue_position(job.id)
            if position is not None:
                out.queue_position = position
                break
    return out


@router.get("", response_model=list[JobOut])
def list_jobs(user: CurrentUser, session: SessionDep, request: Request,
              limit: int = Query(20, ge=1, le=100)) -> list[JobOut]:
    jobs = session.scalars(select(Job).where(Job.user_id == user.id).order_by(Job.created_at.desc()).limit(limit))
    return [_out(request, job) for job in jobs]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str, user: CurrentUser, session: SessionDep, request: Request) -> JobOut:
    return _out(request, _owned_job(session, user, job_id))


@router.get("/{job_id}/logs", response_model=list[JobEventOut])
def job_logs(job_id: str, user: CurrentUser, session: SessionDep, request: Request,
             after: int = Query(0, ge=0)) -> list:
    _owned_job(session, user, job_id)
    return request.app.state.jobs.events_after(job_id, after, limit=1000)


@router.post("/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: str, user: CurrentUser, session: SessionDep, request: Request) -> Job:
    job = _owned_job(session, user, job_id)
    if job.is_finished:
        raise ConflictError(f"Job already {job.status}")
    state = request.app.state
    live = state.runner.cancel(job_id) or state.execution_runner.cancel(job_id) or state.app_runner.cancel(job_id)
    if not live:
        # Not running in this process (e.g. queued before a restart): finish it here.
        request.app.state.jobs.finish(job_id, "cancelled", message="Cancelled")
        generation = session.scalar(select(Generation).where(Generation.job_id == job_id))
        if generation is not None and generation.status in ACTIVE_GENERATION_STATUSES:
            generation.status = "cancelled"
            generation.project.status = "cancelled"
        execution = session.scalar(select(Execution).where(Execution.job_id == job_id))
        if execution is not None and execution.status in ACTIVE_EXECUTION_STATUSES:
            execution.status = "cancelled"
    session.expire_all()
    return session.get(Job, job_id)


@router.get("/{job_id}/events")
async def job_events(job_id: str, user: CurrentUser, request: Request, after: int = Query(0, ge=0)) -> StreamingResponse:
    """Server-Sent Events: ``progress`` events, then one ``end`` event with the final job state."""
    store = request.app.state.jobs
    poll = request.app.state.settings.job_event_poll_seconds
    job = await asyncio.to_thread(store.get, job_id)
    if job is None or job.user_id != user.id:
        raise NotFoundError("Job not found")

    async def stream() -> AsyncIterator[str]:
        last_id = after
        started = last_beat = time.monotonic()
        while True:
            events = await asyncio.to_thread(store.events_after, job_id, last_id)
            for event in events:
                last_id = event.id
                payload = JobEventOut.model_validate(event).model_dump(mode="json")
                yield f"id: {event.id}\nevent: progress\ndata: {json.dumps(payload)}\n\n"
            current = await asyncio.to_thread(store.get, job_id)
            if current is None or (current.is_finished and not events):
                final = JobOut.model_validate(current).model_dump(mode="json") if current else {"status": "deleted"}
                yield f"event: end\ndata: {json.dumps(final)}\n\n"
                return
            now = time.monotonic()
            if now - started > STREAM_MAX_SECONDS:
                yield "event: timeout\ndata: {}\n\n"
                return
            if now - last_beat > HEARTBEAT_SECONDS:
                last_beat = now
                yield ": keep-alive\n\n"
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
