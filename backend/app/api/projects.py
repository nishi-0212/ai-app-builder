"""Project listing, inspection, file browsing and deletion."""

from __future__ import annotations

import logging
import re
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, GenerationDep, SessionDep, SettingsDep, get_owned_project
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.conversation import Conversation
from app.models.project import Project
from app.schemas.project import (
    ConversationOut,
    FileContentOut,
    FileEntryOut,
    GenerationSummary,
    ProjectDetailOut,
    ProjectOut,
    ProjectUpdate,
)
from app.services.execution.sandbox import ExecutionPaths, remove_execution_dir
from app.utils.file_utils import UnsafePathError, iter_project_files, read_text_file, remove_tree_within
from app.utils.language_detector import detect_language

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/projects", tags=["projects"])

MAX_LISTED_FILES = 2000
MAX_READ_BYTES = 1_000_000


@router.get("", response_model=list[ProjectOut])
def list_projects(user: CurrentUser, session: SessionDep) -> list[Project]:
    return list(session.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.id.desc())))


@router.get("/{project_id}", response_model=ProjectDetailOut)
def get_project(project_id: int, user: CurrentUser, session: SessionDep, request: Request, service: GenerationDep) -> ProjectDetailOut:
    project = get_owned_project(session, user, project_id)
    out = ProjectDetailOut.model_validate(project, from_attributes=True)
    generation = service.latest(session, project.id)
    if generation is not None:
        files = generation.files or []
        out.latest_generation = GenerationSummary(
            id=generation.id,
            status=generation.status,
            stage=generation.stage,
            job_id=generation.job_id,
            validation_status=(generation.validation or {}).get("status"),
            files_generated=sum(1 for f in files if f.get("status") in ("generated", "corrected")),
            files_planned=len(files),
            error=generation.error,
            created_at=generation.created_at,
            completed_at=generation.completed_at,
        )
    out.active_job_id = request.app.state.jobs.active_job_for_project(project.id)
    return out


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(project_id: int, body: ProjectUpdate, user: CurrentUser, session: SessionDep) -> Project:
    """Rename a project or change its description (files on disk are not moved)."""
    project = get_owned_project(session, user, project_id)
    if body.name is not None:
        name = " ".join(body.name.split())
        if not name:
            raise BadRequestError("The name cannot be empty")
        clash = session.scalar(select(Project.id).where(
            Project.user_id == user.id, Project.name == name, Project.id != project.id))
        if clash:
            raise ConflictError(f"You already have a project named '{name}'")
        project.name = name
    if body.description is not None:
        project.description = body.description.strip() or None
    session.flush()
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: int,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    request: Request,
    confirm: str = Query(..., description="Must equal the project's name: deleting removes its files from disk"),
) -> None:
    """Delete a project and its files. Requires ``confirm=<project name>`` as explicit approval."""
    project = get_owned_project(session, user, project_id)
    if confirm != project.name:
        raise BadRequestError("Deletion not confirmed: 'confirm' must equal the project name exactly")
    if request.app.state.jobs.active_job_for_project(project.id):
        raise ConflictError("A job is running for this project; cancel it first")
    parent = settings.generated_projects_dir if project.project_type == "generated" else settings.github_projects_dir
    try:
        remove_tree_within(Path(project.path), parent)
    except UnsafePathError as exc:
        raise ConflictError(f"Project files were not deleted: {exc}") from exc
    except OSError as exc:  # e.g. a file is open in another program on Windows
        raise ConflictError(f"Project files could not be deleted ({exc.strerror}); close programs using them and retry") from exc
    try:  # the execution sandbox (copy, installed packages, logs, Docker volumes) goes too
        remove_execution_dir(ExecutionPaths.for_project(settings, project.id), settings.execution_dir)
        if settings.execution_backend != "host":
            request.app.state.execution.docker.remove_project_volumes(project.id)
    except OSError:
        logger.warning("Could not remove the execution workspace of project %s", project.id)
    session.delete(project)


def _root(project: Project) -> Path:
    root = Path(project.path)
    if not root.is_dir():
        raise NotFoundError("The project folder does not exist on disk")
    return root


@router.get("/{project_id}/files", response_model=list[FileEntryOut])
def list_files(project_id: int, user: CurrentUser, session: SessionDep) -> list[FileEntryOut]:
    project = get_owned_project(session, user, project_id)
    return [
        FileEntryOut(path=rel, size=full.stat().st_size, language=detect_language(rel))
        for rel, full in iter_project_files(_root(project), max_files=MAX_LISTED_FILES)
    ]


@router.get("/{project_id}/files/content", response_model=FileContentOut)
def read_file(
    project_id: int, user: CurrentUser, session: SessionDep, path: str = Query(..., max_length=300)
) -> FileContentOut:
    project = get_owned_project(session, user, project_id)
    root = _root(project)
    try:
        content = read_text_file(root, path, max_bytes=MAX_READ_BYTES)
    except UnsafePathError as exc:
        raise BadRequestError(str(exc)) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("File not found") from exc
    if "\x00" in content:
        raise BadRequestError("Binary files cannot be displayed")
    clean = path.replace("\\", "/").lstrip("./")
    return FileContentOut(path=clean, size=len(content.encode("utf-8")), language=detect_language(clean), content=content)


@router.get("/{project_id}/conversations", response_model=list[ConversationOut])
def conversations(project_id: int, user: CurrentUser, session: SessionDep) -> list[Conversation]:
    project = get_owned_project(session, user, project_id)
    return list(
        session.scalars(select(Conversation).where(Conversation.project_id == project.id).order_by(Conversation.id))
    )


MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024


@router.get("/{project_id}/download")
def download_project(project_id: int, user: CurrentUser, session: SessionDep) -> StreamingResponse:
    """The project's files as a zip (without git history, installed packages or caches)."""
    project = get_owned_project(session, user, project_id)
    root = _root(project)
    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    total = 0
    with zipfile.ZipFile(spool, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel, full in iter_project_files(root, max_files=20_000):
            total += full.stat().st_size
            if total > MAX_DOWNLOAD_BYTES:
                spool.close()
                raise BadRequestError("The project is too large to download as a zip (over 200 MB)")
            archive.write(full, rel)
    spool.seek(0)
    filename = (re.sub(r"[^A-Za-z0-9._-]+", "-", project.name).strip("-.") or f"project-{project.id}")[:80] + ".zip"

    def chunks():
        try:
            while block := spool.read(1024 * 1024):
                yield block
        finally:
            spool.close()

    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})
