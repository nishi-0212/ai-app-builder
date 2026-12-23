"""Background job execution.

``JobRunner`` is the interface the API uses. ``LocalJobRunner`` runs jobs as
asyncio tasks inside the API process, with a global concurrency limit. It is
the local fallback the specification asks for: on this Windows machine Redis is
not installed and RQ's default worker needs ``os.fork``. AI calls are network
I/O, so running them on the event loop does not block ordinary API requests;
CPU/disk-heavy steps are pushed to worker threads by the job code itself.

A Redis/RQ runner can implement the same ``submit``/``cancel`` contract later
without changing the API or the pipeline (job state already lives in SQLite).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.logging import redact
from app.services.jobs.job_store import JobStore

logger = logging.getLogger(__name__)


class JobFailed(Exception):
    """Raised by job code to finish a job as failed with a user-facing message."""

    def __init__(self, message: str, *, result: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.result = result


class JobCancelled(Exception):
    """Raised by job code when it notices a cancellation request."""


class JobContext:
    """What a running job may do: report progress, log, and check for cancellation."""

    def __init__(self, store: JobStore, job_id: str):
        self.store = store
        self.job_id = job_id

    def progress(self, percent: int, message: str) -> None:
        self.store.event(self.job_id, message, progress=percent)

    def log(self, message: str, *, level: str = "info") -> None:
        self.store.event(self.job_id, message, level=level)

    def raise_if_cancelled(self) -> None:
        if self.store.cancel_requested(self.job_id):
            raise JobCancelled()


# Job code owns its domain records: it should catch cancellation/failure, update
# them, and re-raise so the runner records the job outcome.
JobFunction = Callable[[JobContext], Awaitable[dict[str, Any] | None]]


class JobRunner(Protocol):
    def submit(self, job_id: str, fn: JobFunction) -> None: ...

    def cancel(self, job_id: str) -> bool: ...

    async def shutdown(self) -> None: ...


class LocalJobRunner:
    def __init__(self, store: JobStore, *, max_concurrency: int):
        self.store = store
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._waiting: list[str] = []  # queued jobs, in the order they will start

    def queue_position(self, job_id: str) -> int | None:
        """1 for the next job to start, 2 for the one after, ...; None if it is not waiting here."""
        try:
            return self._waiting.index(job_id) + 1
        except ValueError:
            return None

    @property
    def active_jobs(self) -> list[str]:
        return [job_id for job_id, task in self._tasks.items() if not task.done()]

    def submit(self, job_id: str, fn: JobFunction) -> None:
        """Schedule a job. Must be called from the running event loop."""
        task = asyncio.get_running_loop().create_task(self._run(job_id, fn), name=f"job-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))

    async def _run(self, job_id: str, fn: JobFunction) -> None:
        ctx = JobContext(self.store, job_id)
        self._waiting.append(job_id)
        try:
            if self._semaphore.locked():
                self.store.event(job_id, "Waiting for another job to finish")
            await self._semaphore.acquire()
        except asyncio.CancelledError:  # stopped while waiting for a slot
            self._waiting.remove(job_id)
            self.store.finish(job_id, "cancelled", message="Cancelled")
            return
        self._waiting.remove(job_id)
        try:
            try:
                ctx.raise_if_cancelled()
                self.store.mark_running(job_id)
                result = await fn(ctx)
            finally:
                self._semaphore.release()
            self.store.finish(job_id, "succeeded", message="Completed", result=result)
        except (asyncio.CancelledError, JobCancelled):
            self.store.finish(job_id, "cancelled", message="Cancelled")
        except JobFailed as exc:
            self.store.finish(job_id, "failed", message=exc.message, error=exc.message, result=exc.result)
        except Exception as exc:  # never let a job crash silently
            logger.exception("Job %s crashed", job_id)
            error = redact(f"{type(exc).__name__}: {exc}")
            self.store.finish(job_id, "failed", message="Internal error while running the job", error=error)

    def cancel(self, job_id: str) -> bool:
        """Request cancellation; interrupts an in-flight AI call. Returns True if the job was live here."""
        self.store.request_cancel(job_id)
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    async def wait(self, job_id: str) -> None:
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
