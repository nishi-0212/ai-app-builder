"""Prompt-based code modification: propose -> review diff -> approve/apply or reject -> revert. History."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep, get_owned_project
from app.core.exceptions import AppError, NotFoundError
from app.models.modification import Modification
from app.schemas.modification import (
    ApplyIn,
    ApplyOut,
    FileChangeOut,
    HistoryOut,
    ModificationOut,
    ModificationRef,
    ModificationSummaryOut,
    ModifyIn,
    ModifyOut,
)
from app.services.github.repository_manager import GitOperationError
from app.services.modification.modification_service import ModificationService

router = APIRouter(prefix="/api/projects", tags=["modifications"])


def modification_out(mod: Modification) -> ModificationOut:
    files = [FileChangeOut(path=e["path"], action=e["action"], description=e.get("description", ""),
                           additions=e["additions"], deletions=e["deletions"], flags=e["flags"], diff=e["diff"])
             for e in mod.proposal or []]
    summary = ModificationSummaryOut.model_validate(mod)
    return ModificationOut(
        **summary.model_dump(), plan=mod.plan, context=mod.context, files=files, validation=mod.validation,
        warnings=mod.warnings or [], requires=ModificationService.requirements(mod) if mod.approval_status == "pending"
        else [], execution_status=mod.execution_status, branch=mod.branch, base_commit=mod.base_commit,
        checkpoint_commit=mod.checkpoint_commit, revert_commit=mod.revert_commit,
        correction_attempts=mod.correction_attempts, ai_requests=mod.ai_requests, applied_at=mod.applied_at,
        reverted_at=mod.reverted_at, options=mod.options)


@router.post("/{project_id}/modify", response_model=ModifyOut, status_code=status.HTTP_202_ACCEPTED)
async def modify(project_id: int, body: ModifyIn, user: CurrentUser, request: Request) -> ModifyOut:
    """Start preparing a modification proposal (background job). Nothing in the project changes until approved."""
    service: ModificationService = request.app.state.modification
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project = get_owned_project(session, user, project_id)
        mod, job_id = service.start(session, user, project, body)
        session.flush()
        out = ModifyOut(modification=ModificationSummaryOut.model_validate(mod), job_id=job_id,
                        events_url=f"/api/jobs/{job_id}/events")
    service.submit(out.modification.id, job_id)
    return out


@router.get("/{project_id}/changes", response_model=list[ModificationSummaryOut])
def list_changes(project_id: int, user: CurrentUser, session: SessionDep,
                 status_filter: str | None = Query(None, alias="status")) -> list[Modification]:
    get_owned_project(session, user, project_id)
    query = select(Modification).where(Modification.project_id == project_id)
    if status_filter:
        query = query.where(Modification.approval_status == status_filter)
    return list(session.scalars(query.order_by(Modification.id.desc()).limit(200)))


@router.get("/{project_id}/changes/{modification_id}", response_model=ModificationOut)
def get_change(project_id: int, modification_id: int, user: CurrentUser, session: SessionDep) -> ModificationOut:
    """Plan, retrieved context, per-file diffs, validation report and the approvals the apply call needs."""
    get_owned_project(session, user, project_id)
    return modification_out(ModificationService.get(session, project_id, modification_id))


@router.get("/{project_id}/changes/{modification_id}/diff", response_class=PlainTextResponse)
def get_change_diff(project_id: int, modification_id: int, user: CurrentUser, session: SessionDep) -> PlainTextResponse:
    """The whole proposal as one unified diff (text/x-diff)."""
    get_owned_project(session, user, project_id)
    mod = ModificationService.get(session, project_id, modification_id)
    return PlainTextResponse(mod.diff or "", media_type="text/x-diff")


@router.post("/{project_id}/changes/apply", response_model=ApplyOut)
async def apply_change(project_id: int, body: ApplyIn, user: CurrentUser, request: Request) -> ApplyOut:
    """Approve and apply a pending proposal: checkpoint, write the files, commit locally (never pushed)."""
    service: ModificationService = request.app.state.modification
    with request.app.state.db.session() as session:
        get_owned_project(session, session.merge(user), project_id)
    result = await service.apply(project_id, body)
    started = None
    if body.run_tests:
        execution = request.app.state.execution
        with request.app.state.db.session() as session:
            user = session.merge(user)
            project = get_owned_project(session, user, project_id)
            mod = service.get(session, project_id, body.modification_id)
            try:
                run, job_id = execution.start_tests_after_apply(session, user, project, mod, body.allow_host_execution)
                session.flush()
                started = (run.id, job_id)
                result["tests"].update(executed=True, execution_id=run.id, job_id=job_id,
                                       note=f"Started: {run.kind} `{run.command}`; follow it at /api/jobs/{job_id}/events")
            except AppError as exc:
                result["tests"]["error"] = exc.message
        if started:
            execution.submit(*started)
    with request.app.state.db.session() as session:
        mod = service.get(session, project_id, body.modification_id)
        return ApplyOut(modification=modification_out(mod), **result)


@router.post("/{project_id}/changes/reject", response_model=ModificationOut)
def reject_change(project_id: int, body: ModificationRef, user: CurrentUser, session: SessionDep,
                  request: Request) -> ModificationOut:
    get_owned_project(session, user, project_id)
    return modification_out(request.app.state.modification.reject(session, project_id, body.modification_id))


@router.post("/{project_id}/changes/revert", response_model=ModificationOut)
async def revert_change(project_id: int, body: ModificationRef, user: CurrentUser, request: Request) -> ModificationOut:
    """Roll an applied modification back to its checkpoint (as a new local commit)."""
    service: ModificationService = request.app.state.modification
    with request.app.state.db.session() as session:
        get_owned_project(session, session.merge(user), project_id)
    await service.revert(project_id, body.modification_id)
    with request.app.state.db.session() as session:
        return modification_out(service.get(session, project_id, body.modification_id))


@router.get("/{project_id}/history", response_model=HistoryOut)
async def history(project_id: int, user: CurrentUser, request: Request,
                  limit: int = Query(30, ge=1, le=200)) -> HistoryOut:
    """Branch, working tree, local commits (with the modification that made them) and modification records."""
    service: ModificationService = request.app.state.modification
    with request.app.state.db.session() as session:
        project = get_owned_project(session, session.merge(user), project_id)
        data = await asyncio.to_thread(service.history, session, project, limit)
        data["modifications"] = [ModificationSummaryOut.model_validate(m) for m in data["modifications"]]
        return HistoryOut(**data)


@router.get("/{project_id}/history/{commit}/diff", response_class=PlainTextResponse)
async def commit_diff(project_id: int, commit: str, user: CurrentUser, request: Request) -> PlainTextResponse:
    service: ModificationService = request.app.state.modification
    with request.app.state.db.session() as session:
        project = get_owned_project(session, session.merge(user), project_id)
        root = Path(project.path)
    if not service.workspace.is_repository(root):
        raise NotFoundError("This project has no git history yet")
    try:
        text = await asyncio.to_thread(service.workspace.show, root, commit)
    except GitOperationError as exc:
        raise NotFoundError(f"Commit not found: {exc.message}") from None
    return PlainTextResponse(text, media_type="text/x-diff")
