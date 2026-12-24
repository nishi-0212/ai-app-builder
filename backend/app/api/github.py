"""GitHub repository connection and codebase analysis endpoints."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep, get_owned_project
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.models.project import Project
from app.models.repository import CodeFile, Repository
from app.schemas.github import (
    CodeFileOut,
    ConnectStartOut,
    GitHubAccountOut,
    GitHubConnectIn,
    GitHubConnectOut,
    GitHubStatusOut,
    GitHubStructureOut,
    GitHubSummaryOut,
    PreviewOut,
    ReanalyzeIn,
    RepositoryOut,
    SendChangesIn,
    SendChangesOut,
    SendStatusOut,
    StructureNode,
)
from app.schemas.project import ProjectOut
from app.services.github.change_sender import ChangeSender
from app.services.github.github_account import DEFAULT_RETURN, GitHubAccounts, safe_return
from app.utils.file_utils import UnsafePathError, normalize_relative_path

router = APIRouter(prefix="/api/github", tags=["github"])


# ---- "Connect GitHub": the person's own GitHub account (declared before the /{project_id} routes) ------------------
@router.get("/account", response_model=GitHubAccountOut)
def github_account(user: CurrentUser, request: Request) -> GitHubAccountOut:
    with request.app.state.db.session() as session:
        return GitHubAccountOut(**GitHubAccounts(request.app.state.github).status(session.merge(user)))


@router.get("/oauth/start", response_model=ConnectStartOut)
def connect_start(user: CurrentUser, request: Request, return_to: str | None = Query(None, max_length=300)) -> ConnectStartOut:
    """The link to GitHub's "Authorize" page. GitHub then sends the browser back to /oauth/callback."""
    accounts = GitHubAccounts(request.app.state.github)
    return ConnectStartOut(url=accounts.authorize_url(user.id, request.app.state.jwt_secret, return_to))


@router.get("/oauth/callback", include_in_schema=False)
async def connect_callback(request: Request, code: str | None = Query(None, max_length=200),
                           state: str | None = Query(None, max_length=2000),
                           error: str | None = Query(None, max_length=200)) -> RedirectResponse:
    """GitHub sends the browser here (no sign-in header on this request: ``state`` says who it is for)."""
    def back(path: str, **query: str) -> RedirectResponse:
        return RedirectResponse(f"{safe_return(path)}{'&' if '?' in path else '?'}{urlencode(query)}", status_code=303)

    if error or not code or not state:
        return back(DEFAULT_RETURN, github="error", message="GitHub was not connected (access was not allowed).")
    try:
        _, path, _login = await GitHubAccounts(request.app.state.github).finish(code, state, request.app.state.jwt_secret)
    except AppError as exc:
        return back(DEFAULT_RETURN, github="error", message=exc.message)
    return back(path, github="connected")


@router.delete("/account", status_code=status.HTTP_204_NO_CONTENT)
async def github_disconnect(user: CurrentUser, request: Request) -> None:
    """Forget the connected account (and withdraw this app's permission on GitHub)."""
    await GitHubAccounts(request.app.state.github).disconnect(user.id)


def _repo_project(session, user, project_id: int) -> tuple[Project, Repository]:
    project = get_owned_project(session, user, project_id)
    if project.project_type != "github" or project.repository is None:
        raise NotFoundError("This project is not a connected GitHub repository")
    return project, project.repository


def repository_out(repo: Repository) -> RepositoryOut:
    return RepositoryOut(
        owner=repo.owner, name=repo.name, url=repo.url, clone_url=repo.clone_url, protocol=repo.protocol,
        default_branch=repo.default_branch, branch=repo.branch, branches=repo.branches or [],
        is_private=repo.is_private, description=repo.description, head_commit=repo.head_commit,
        disk_bytes=repo.disk_bytes, file_count=repo.file_count, cloned_at=repo.cloned_at,
        analyzed_at=repo.analyzed_at, token_saved=repo.encrypted_token is not None,
        external_ai_allowed=repo.external_ai_allowed, last_error=repo.last_error,
    )


@router.post("/connect", response_model=GitHubConnectOut, status_code=status.HTTP_202_ACCEPTED)
async def connect(body: GitHubConnectIn, user: CurrentUser, request: Request) -> GitHubConnectOut:
    """Validate, clone and analyse a GitHub repository (background job). The remote is never modified."""
    service = request.app.state.github
    account = GitHubAccounts(service).token_for(user.id)  # the person's connected GitHub account opens private repos
    await service.check_repository(body, fallback_token=account)  # a wrong link fails here, on the form
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project, repo, job_id, token = service.connect(session, user, body)
        if not token and repo.protocol == "https":
            token = account
        out = GitHubConnectOut(project=ProjectOut.model_validate(project), job_id=job_id,
                               events_url=f"/api/jobs/{job_id}/events")
    service.submit_connect(out.project.id, job_id, token, ai_summary=body.ai_summary)
    return out


@router.post("/{project_id}/retry", response_model=GitHubConnectOut, status_code=status.HTTP_202_ACCEPTED)
async def retry(project_id: int, user: CurrentUser, request: Request) -> GitHubConnectOut:
    """Run a failed import again with the same link and branch."""
    service = request.app.state.github
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project = get_owned_project(session, user, project_id)
        job_id, token = service.retry(session, user, project)
        if not token and project.repository.protocol == "https":
            token = GitHubAccounts(service).token_for(user.id)
        out = GitHubConnectOut(project=ProjectOut.model_validate(project), job_id=job_id,
                               events_url=f"/api/jobs/{job_id}/events")
    service.submit_connect(project_id, job_id, token, ai_summary=True)
    return out


@router.post("/{project_id}/reanalyze", response_model=GitHubConnectOut, status_code=status.HTTP_202_ACCEPTED)
async def reanalyze(project_id: int, body: ReanalyzeIn, user: CurrentUser, request: Request) -> GitHubConnectOut:
    """Re-scan the local clone (no network access) and rebuild the summary."""
    service = request.app.state.github
    with request.app.state.db.session() as session:
        user = session.merge(user)
        project = get_owned_project(session, user, project_id)
        job_id = service.reanalyze(session, user, project)
        out = GitHubConnectOut(project=ProjectOut.model_validate(project), job_id=job_id,
                               events_url=f"/api/jobs/{job_id}/events")
    service.submit_analysis(project_id, job_id, ai_summary=body.ai_summary)
    return out


@router.get("/{project_id}/status", response_model=GitHubStatusOut)
async def repo_status(
    project_id: int, user: CurrentUser, request: Request,
    check_remote: bool = Query(False, description="Also ask GitHub whether the branch has new commits"),
) -> GitHubStatusOut:
    service = request.app.state.github
    with request.app.state.db.session() as session:
        project, repo = _repo_project(session, session.merge(user), project_id)
        project_out, repo_out = ProjectOut.model_validate(project), repository_out(repo)
    root = Path(project_out.path)
    head = tree = None
    commits: list[dict] = []
    if (root / ".git").is_dir():
        info = await asyncio.to_thread(service.git.head, root)
        head = {"commit": info.commit, "summary": info.summary, "author": info.author,
                "committed_at": info.committed_at.isoformat(), "branch": info.branch}
        tree = await asyncio.to_thread(service.git.status, root)
        commits = await asyncio.to_thread(service.git.recent_commits, root, limit=5)
    remote = None
    if check_remote and head is not None:
        remote = await service.remote_state(repo, head["commit"])
    return GitHubStatusOut(
        project=project_out, repository=repo_out, head=head, working_tree=tree, recent_commits=commits,
        active_job_id=request.app.state.jobs.active_job_for_project(project_id), remote=remote,
    )


@router.get("/{project_id}/structure", response_model=GitHubStructureOut)
def structure(
    project_id: int, user: CurrentUser, session: SessionDep,
    path: str | None = Query(None, max_length=300, description="Show only this sub-directory"),
    max_depth: int = Query(3, ge=1, le=20),
) -> GitHubStructureOut:
    """Directory tree of the indexed repository with language/category per file."""
    _repo_project(session, user, project_id)
    prefix = ""
    if path:
        try:
            prefix = normalize_relative_path(path.rstrip("/") + "/x")[:-1]
        except UnsafePathError as exc:
            raise BadRequestError(str(exc)) from exc
    rows = session.execute(
        select(CodeFile.path, CodeFile.language, CodeFile.category, CodeFile.size, CodeFile.lines)
        .where(CodeFile.project_id == project_id)
        .order_by(CodeFile.path)
    ).all()
    rows = [r for r in rows if r.path.startswith(prefix)]
    if not rows and prefix:
        raise NotFoundError("No indexed files under that path")
    root = StructureNode(name=prefix.rstrip("/").rsplit("/", 1)[-1] or "/", path=prefix.rstrip("/"), type="dir",
                         files=0, children=[])
    dirs: dict[str, StructureNode] = {"": root}
    for r in rows:
        rel = r.path[len(prefix):]
        parts = rel.split("/")
        parent = root
        parent.files = (parent.files or 0) + 1
        parent.size += r.size
        key = ""
        cut = False
        for depth, part in enumerate(parts[:-1], start=1):
            key = f"{key}/{part}" if key else part
            if depth > max_depth:
                cut = True
                parent.truncated = True
                break
            node = dirs.get(key)
            if node is None:
                node = StructureNode(name=part, path=prefix + key, type="dir", files=0, children=[])
                dirs[key] = node
                parent.children.append(node)  # type: ignore[union-attr]
            node.files = (node.files or 0) + 1
            node.size += r.size
            parent = node
        if not cut and len(parts) <= max_depth:
            parent.children.append(StructureNode(  # type: ignore[union-attr]
                name=parts[-1], path=r.path, type="file", size=r.size, language=r.language, category=r.category,
                lines=r.lines))
        elif not cut:
            parent.truncated = True
    return GitHubStructureOut(
        root=root, total_files=len(rows),
        by_category=dict(Counter(r.category for r in rows).most_common()),
        by_language=dict(Counter(r.language for r in rows).most_common()),
    )


@router.get("/{project_id}/summary", response_model=GitHubSummaryOut)
def summary(project_id: int, user: CurrentUser, session: SessionDep) -> GitHubSummaryOut:
    """Structured codebase summary (languages, frameworks, dependencies, entry points, routes, models) plus the AI narrative."""
    _, repo = _repo_project(session, user, project_id)
    return GitHubSummaryOut(repository=repository_out(repo), analysis=repo.analysis, ai_summary=repo.ai_summary,
                            ai_summary_error=repo.ai_summary_error)


@router.get("/{project_id}/file", response_model=CodeFileOut)
def file_index(project_id: int, user: CurrentUser, session: SessionDep,
               path: str = Query(..., max_length=300)) -> CodeFileOut:
    """Index entry for one file: symbols (functions, classes, components...), imports and facts."""
    _repo_project(session, user, project_id)
    row = session.scalar(select(CodeFile).where(CodeFile.project_id == project_id,
                                                CodeFile.path == path.replace("\\", "/").lstrip("./")))
    if row is None:
        raise NotFoundError("File not found in the index")
    return CodeFileOut(path=row.path, language=row.language, category=row.category, size=row.size, lines=row.lines,
                       parse_status=row.parse_status, symbols=row.symbols or [], imports=row.imports or [],
                       facts=row.facts)


@router.delete("/{project_id}/token", status_code=status.HTTP_204_NO_CONTENT)
def forget_token(project_id: int, user: CurrentUser, session: SessionDep) -> None:
    """Delete the saved (encrypted) access token."""
    _, repo = _repo_project(session, user, project_id)
    repo.encrypted_token = None


# ---- sending applied changes back to GitHub (only on the user's click), and the preview of them -------------------
@router.get("/{project_id}/send", response_model=SendStatusOut)
async def send_status(project_id: int, user: CurrentUser, request: Request) -> SendStatusOut:
    """What "Send to GitHub" would send now. Nothing is sent."""
    sender = ChangeSender(request.app.state.github)
    with request.app.state.db.session() as session:
        project, repo = _repo_project(session, session.merge(user), project_id)
        pending = await asyncio.to_thread(sender.pending, project)
        reason = None
        if repo.protocol != "https":
            reason = "ssh"
        elif not pending.commits:
            reason = "nothing_to_send"
        me = session.merge(user)
        return SendStatusOut(changes=pending.commits[-50:], token_saved=repo.encrypted_token is not None,
                             account_connected=bool(me.github_token), account_login=me.github_login,
                             connect_available=request.app.state.settings.github_oauth_enabled,
                             can_send=reason is None, reason=reason, pull_request=sender.latest(repo))


@router.post("/{project_id}/send", response_model=SendChangesOut)
async def send_changes(project_id: int, body: SendChangesIn, user: CurrentUser, request: Request) -> SendChangesOut:
    """Push the applied changes to a new branch and open a pull request. Needs confirm=true."""
    sender = ChangeSender(request.app.state.github)
    with request.app.state.db.session() as session:
        project, _repo = _repo_project(session, session.merge(user), project_id)
        out = await sender.send(session, project, confirm=body.confirm, save_token=body.save_token, title=body.title,
                                token=body.token.get_secret_value() if body.token else None)
        return SendChangesOut(**out)


@router.get("/{project_id}/preview", response_model=PreviewOut)
async def preview(project_id: int, user: CurrentUser, request: Request) -> PreviewOut:
    """The live preview of the last pull request, as the hosting service reported it to GitHub."""
    sender = ChangeSender(request.app.state.github)
    with request.app.state.db.session() as session:
        project, _repo = _repo_project(session, session.merge(user), project_id)
        return PreviewOut(**await sender.preview(project))
