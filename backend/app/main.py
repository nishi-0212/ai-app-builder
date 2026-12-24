"""FastAPI application factory. Only wiring lives here; logic lives in services."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import ai, execution, generation, github, health, jobs, modifications, preview, projects, users
from app.core.config import Settings, get_settings
from app.core.credentials import TokenCipher, resolve_credential_key
from app.core.exceptions import register_exception_handlers
from app.core.frontend import mount_frontend
from app.core.logging import configure_logging
from app.core.security import SlidingWindowRateLimiter, resolve_jwt_secret
from app.core.storage import storage_status
from app.database.connection import Database
from app.database.migrate import upgrade_to_head
from app.services.email_sender import EmailSender
from app.services.execution.docker_manager import DockerManager
from app.services.execution.execution_service import ExecutionService
from app.services.generation.generation_service import GenerationService
from app.services.github.github_service import GitHubService
from app.services.modification.modification_service import ModificationService
from app.services.jobs.job_store import JobStore
from app.services.jobs.runner import LocalJobRunner
from app.services.llm import local_settings as local_ai_settings
from app.services.project_paths import repair_moved_projects
from app.services.llm.provider_manager import ProviderManager, build_provider_manager
from app.services.llm.usage_tracker import UsageTracker

logger = logging.getLogger(__name__)


class _AppCORS(CORSMiddleware):
    """The API's CORS rules; preview pages (``/preview/...``) answer their own cross-origin checks, because a
    sandboxed app page has no origin of its own (see app/api/preview.py)."""

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope["type"] == "http" and scope.get("path", "").startswith("/preview/"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    *,
    ai_transport: httpx.AsyncBaseTransport | None = None,
    email_transport: httpx.AsyncBaseTransport | None = None,
    provider_manager: ProviderManager | None = None,
) -> FastAPI:
    """Build the app.

    ``ai_transport`` / ``provider_manager`` let tests substitute the network
    layer; production code never passes them.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.secret_values())

    for folder in (settings.data_dir, settings.generated_projects_dir, settings.github_projects_dir, settings.execution_dir):
        folder.mkdir(parents=True, exist_ok=True)
    storage = storage_status(settings)
    logger.info("Data folder: %s; projects: %s; database: %s", storage.data_dir, storage.workspaces_dir, storage.database)
    if not storage.persistent:
        logger.warning("DATA WILL BE LOST ON RESTART: %s", storage.reason)

    if settings.auto_migrate:
        upgrade_to_head(settings.resolved_database_url)

    db = Database(settings.resolved_database_url)
    usage = UsageTracker(db)
    local_ai_settings.load(settings)  # addresses of the AI on this computer saved from Settings
    manager = provider_manager or build_provider_manager(settings, usage, transport=ai_transport)
    job_store = JobStore(db)
    runner = LocalJobRunner(job_store, max_concurrency=settings.max_concurrent_generation_jobs)
    generation_service = GenerationService(settings, db, manager, job_store, runner)
    github_service = GitHubService(settings, db, manager, job_store, runner, TokenCipher(resolve_credential_key(settings)))
    modification_service = ModificationService(settings, db, manager, job_store, runner, github_service.git)
    # Executions get their own concurrency limit: a long-running app must not block AI generation jobs.
    execution_runner = LocalJobRunner(job_store, max_concurrency=settings.execution_max_concurrent)
    # Started web apps run for up to 30 minutes: their own slots, so setup and tests never wait behind them.
    app_runner = LocalJobRunner(job_store, max_concurrency=settings.execution_max_running_apps)
    execution_service = ExecutionService(settings, db, job_store, execution_runner, DockerManager(settings),
                                         app_runner=app_runner)
    repair_moved_projects(db, settings)  # the app's folder may have been renamed or moved since the last start
    # Work left running by a previous process can never finish: report it honestly.
    interrupted = (job_store.recover_interrupted() + generation_service.recover_interrupted()
                   + github_service.recover_interrupted() + modification_service.recover_interrupted()
                   + execution_service.recover_interrupted())
    if interrupted:
        logger.warning("Marked %d interrupted job/generation record(s) as failed", interrupted)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info("Starting %s %s (%s)", settings.app_name, settings.app_version, settings.environment)
        yield
        await app_runner.shutdown()
        await execution_runner.shutdown()
        await runner.shutdown()
        await manager.aclose()
        db.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Local AI-powered application builder and GitHub code-modification platform (backend).",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.usage = usage
    app.state.ai = manager
    app.state.jwt_secret = resolve_jwt_secret(settings)
    app.state.rate_limiter = SlidingWindowRateLimiter()
    app.state.email = EmailSender(settings, transport=email_transport)
    app.state.jobs = job_store
    app.state.runner = runner
    app.state.generation = generation_service
    app.state.github = github_service
    app.state.modification = modification_service
    app.state.execution = execution_service
    app.state.execution_runner = execution_runner
    app.state.app_runner = app_runner

    app.add_middleware(
        _AppCORS,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )
    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(users.router)
    app.include_router(ai.router)
    app.include_router(generation.router)
    app.include_router(projects.router)
    app.include_router(github.router)
    app.include_router(modifications.router)
    app.include_router(execution.router)
    app.include_router(jobs.router)
    app.include_router(preview.router)
    if settings.serve_frontend:
        mount_frontend(app, settings.frontend_dist_dir)  # last: it must never shadow an API route
    return app


# Run with:  python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000