"""Run, test, lint and install project code in a controlled environment; logs, status, AI debugging."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep, get_owned_project
from app.core.exceptions import NotFoundError
from app.models.execution import Execution
from app.schemas.execution import (
    DebugIn,
    DebugOut,
    EnvironmentOut,
    ExecutionOut,
    ExecutionStartOut,
    ExecutionStatusOut,
    ExecutionSummaryOut,
    InstallIn,
    RunIn,
    TestIn,
)
from app.schemas.modification import ModificationSummaryOut, ModifyIn
from app.services.execution.execution_service import ExecutionService

router = APIRouter(prefix="/api/projects", tags=["execution"])


def _service(request: Request) -> ExecutionService:
    return request.app.state.execution


def _create(request: Request, user, project_id: int, kind: str, body) -> ExecutionStartOut:  # noqa: ANN001
    """Blocking part (file detection, Docker check, database): runs in a worker thread."""
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project = get_owned_project(session, user, project_id)
        execution, job_id = _service(request).start(session, user, project, kind, body)
        session.flush()
        return ExecutionStartOut(execution=ExecutionSummaryOut.model_validate(execution), job_id=job_id,
                                 events_url=f"/api/jobs/{job_id}/events")


async def _start(request: Request, user, project_id: int, kind: str, body) -> ExecutionStartOut:  # noqa: ANN001
    out = await asyncio.to_thread(_create, request, user, project_id, kind, body)
    _service(request).submit(out.execution.id, out.job_id)  # needs the event loop
    return out


@router.get("/{project_id}/environment", response_model=EnvironmentOut)
async def environment(project_id: int, user: CurrentUser, request: Request,
                      refresh: bool = Query(False, description="Re-check Docker now")) -> EnvironmentOut:
    """Detected components (stack, dependencies, run/test/lint commands, install steps), install state, and the
    execution backend that would be used (Docker, or the restricted host runner)."""
    with request.app.state.db.session() as session:
        project = get_owned_project(session, session.merge(user), project_id)
        return EnvironmentOut(**await asyncio.to_thread(_service(request).environment, project, refresh=refresh))


@router.post("/{project_id}/install", response_model=ExecutionStartOut, status_code=status.HTTP_202_ACCEPTED)
async def install(project_id: int, body: InstallIn, user: CurrentUser, request: Request) -> ExecutionStartOut:
    """Install dependencies into an environment outside the project folder. Requires ``approve=true``; without it the
    response (400) lists exactly what would run."""
    return await _start(request, user, project_id, "install", body)


@router.post("/{project_id}/run", response_model=ExecutionStartOut, status_code=status.HTTP_202_ACCEPTED)
async def run(project_id: int, body: RunIn, user: CurrentUser, request: Request) -> ExecutionStartOut:
    """Run the application (background job, time-limited). Follow it at ``events_url``; stop it with
    ``POST /executions/{id}/stop``."""
    return await _start(request, user, project_id, "run", body)


@router.post("/{project_id}/test", response_model=ExecutionStartOut, status_code=status.HTTP_202_ACCEPTED)
async def test(project_id: int, body: TestIn, user: CurrentUser, request: Request) -> ExecutionStartOut:
    """Run the project's tests (``kind=test``) or linter (``kind=lint``); results are parsed into a summary."""
    return await _start(request, user, project_id, body.kind, body)


@router.get("/{project_id}/status", response_model=ExecutionStatusOut)
async def execution_status(project_id: int, user: CurrentUser, request: Request) -> ExecutionStatusOut:
    """What is running now (and whether a server accepts connections), plus the latest result of each kind."""
    with request.app.state.db.session() as session:
        project = get_owned_project(session, session.merge(user), project_id)
        data = await asyncio.to_thread(_service(request).status, session, project)
        return ExecutionStatusOut(
            active=ExecutionSummaryOut.model_validate(data["active"]) if data["active"] else None,
            listening=data["listening"], url=data["url"], preview_url=data["preview_url"], backend=data["backend"],
            latest={k: ExecutionSummaryOut.model_validate(v) for k, v in data["latest"].items()})


@router.get("/{project_id}/logs", response_model=list[ExecutionOut])
def logs(project_id: int, user: CurrentUser, session: SessionDep, kind: str | None = Query(None),
         limit: int = Query(20, ge=1, le=100)) -> list[Execution]:
    """Executions, newest first, with captured stdout/stderr (tail), exit code, duration and parsed results."""
    get_owned_project(session, user, project_id)
    query = select(Execution).where(Execution.project_id == project_id)
    if kind:
        query = query.where(Execution.kind == kind)
    return list(session.scalars(query.order_by(Execution.id.desc()).limit(limit)))


@router.get("/{project_id}/executions/{execution_id}", response_model=ExecutionOut)
def get_execution(project_id: int, execution_id: int, user: CurrentUser, session: SessionDep) -> Execution:
    get_owned_project(session, user, project_id)
    return ExecutionService.get(session, project_id, execution_id)


@router.get("/{project_id}/executions/{execution_id}/log", response_class=PlainTextResponse)
def execution_log(project_id: int, execution_id: int, user: CurrentUser, session: SessionDep,
                  request: Request) -> PlainTextResponse:
    """The full captured log (stdout, with stderr lines marked), up to the configured size cap."""
    get_owned_project(session, user, project_id)
    ExecutionService.get(session, project_id, execution_id)
    path = _service(request).paths(project_id).logs / f"{execution_id}.log"
    if not path.is_file():
        raise NotFoundError("No log file for this execution")
    return PlainTextResponse(path.read_text(encoding="utf-8", errors="replace"))


@router.post("/{project_id}/executions/{execution_id}/stop", response_model=ExecutionSummaryOut)
def stop_execution(project_id: int, execution_id: int, user: CurrentUser, session: SessionDep,
                   request: Request) -> Execution:
    """Stop a running execution: its whole process tree (or container) is killed."""
    get_owned_project(session, user, project_id)
    return _service(request).stop(session, project_id, execution_id)


@router.post("/{project_id}/debug", response_model=DebugOut, status_code=status.HTTP_202_ACCEPTED)
async def debug(project_id: int, body: DebugIn, user: CurrentUser, request: Request) -> DebugOut:
    """AI-assisted debugging of a failed run/test/lint: the error is analysed, the files it names are retrieved,
    and the AI proposes a fix as a normal modification (review the diff, then apply with ``run_tests=true`` to re-run
    the failing command). Limited to ``MAX_CORRECTION_ATTEMPTS`` fixes per failure chain."""
    service = _service(request)
    modification = request.app.state.modification
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project = get_owned_project(session, user, project_id)
        placeholder = ModifyIn(prompt="(debug)", provider=body.provider, model=body.model, local_only=body.local_only)
        mod, job_id = service.start_debug(session, user, project, body.execution_id, placeholder, modification)
        session.flush()
        out = DebugOut(modification=ModificationSummaryOut.model_validate(mod), job_id=job_id,
                       events_url=f"/api/jobs/{job_id}/events", attempt=mod.options["attempt"],
                       max_attempts=request.app.state.settings.max_correction_attempts)
    modification.submit(out.modification.id, job_id)
    return out
