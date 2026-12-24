"""Send the changes applied in a project back to its GitHub repository, and find the preview of them.

Only on the user's explicit request (``confirm=true``), and only what was applied and committed here:
the local commits after the commit that was imported are pushed to a NEW branch (never to the branch
the project was imported from, never with force), and a pull request is opened for the owner to review.
The token is used for that one push (as an HTTP header, never written to the repository's settings).

Hosting services that build previews of pull requests (Render, Vercel, Netlify) report them to GitHub as
deployments with a link; ``preview`` reads that link, so the person sees the changed app without this
server having to build it.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.exceptions import BadRequestError, ConflictError
from app.models.project import Project
from app.models.repository import Repository
from app.services.github.github_account import GitHubAccounts
from app.services.github.repo_url import InvalidRepositoryInput, validate_branch_name, validate_token
from app.services.github.repository_manager import GitOperationError

logger = logging.getLogger(__name__)

PREVIEW_TAG = "[render preview]"  # Render makes previews (in its default "Manual" mode) for PRs with this in the title
PREVIEW_HOSTS = re.compile(r"https://[a-z0-9][a-z0-9.-]*\.(?:onrender\.com|vercel\.app|netlify\.app)(?:/[^\s)<>\]\"'`]*)?",
                           re.IGNORECASE)
WAITING_STATES = ("pending", "queued", "in_progress")
TOKEN_HELP = ("Make a fine-grained token on GitHub (Settings → Developer settings → Personal access tokens) for this "
              "repository with 'Contents: Read and write' and 'Pull requests: Read and write'.")
CONNECT_HELP = "Connect your GitHub account first, so the changes can be sent."
CANNOT_WRITE = ("Your GitHub account can't change this repository. Only its owner, or people they gave access to, "
                "can send changes to it.")
NO_PREVIEW_HELP = ("No preview yet. A preview appears only if this repository is hosted on Render (or Vercel or "
                   "Netlify) with pull request previews switched on. On Render: open the service, then Previews → "
                   "Pull Request Previews → Edit → Automatic (or Manual) → Save.")


@dataclass
class Pending:
    """What would be sent now."""
    commits: list[str]  # subjects, oldest first
    base: str | None


def safe_url(raw: Any) -> str | None:
    """A link from GitHub or a hosting service, shown to the user: https, a host, no user name or password."""
    if not isinstance(raw, str) or len(raw) > 500:
        return None
    try:
        parts = urlsplit(raw.strip())
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    return raw.strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ChangeSender:
    def __init__(self, github) -> None:  # app.state.github (GitHubService)
        self.github = github
        self.settings = github.settings
        self.git = github.git
        self.api = github.api
        self.hooks = self.settings.data_dir / "no-git-hooks"

    # ---- helpers -------------------------------------------------------------------------------
    @staticmethod
    def _check(project: Project) -> Repository:
        repo = project.repository
        if project.project_type != "github" or repo is None:
            raise BadRequestError("Only projects imported from GitHub can send changes back to GitHub")
        if repo.cloned_at is None or not (Path(project.path) / ".git").is_dir():
            raise ConflictError("The repository has not been copied yet")
        return repo

    def saved_token(self, repo: Repository) -> str | None:
        if not repo.encrypted_token:
            return None
        try:
            return self.github.cipher.decrypt(repo.encrypted_token)
        except Exception:  # noqa: BLE001 - a key change makes old tokens unreadable: ask for a new one
            return None

    def token(self, project: Project, repo: Repository) -> str | None:
        """A token saved for this project, else the owner's connected GitHub account."""
        return self.saved_token(repo) or GitHubAccounts(self.github).token_for(project.user_id)

    def _git(self, root: Path, *args: str, token: str | None = None, timeout: float | None = None) -> str:
        self.hooks.mkdir(parents=True, exist_ok=True)
        out, _err = self.git.run_git(["-c", f"core.hooksPath={self.hooks.resolve().as_posix()}", *args], cwd=root,
                                     token=token, timeout=timeout or self.settings.github_ls_remote_timeout_seconds)
        return out

    def pending(self, project: Project) -> Pending:
        """The commits made here (applied changes and their undos) after the imported commit."""
        repo = self._check(project)
        root = Path(project.path)
        base = repo.head_commit
        if not base:
            return Pending([], None)
        try:
            out = self._git(root, "log", "--reverse", "--format=%s", f"{base}..HEAD")
        except GitOperationError:
            return Pending([], base)
        return Pending([line for line in out.splitlines() if line.strip()], base)

    @staticmethod
    def latest(repo: Repository) -> dict[str, Any] | None:
        return (repo.pull_requests or [None])[-1]

    # ---- send ----------------------------------------------------------------------------------
    async def send(self, session, project: Project, *, confirm: bool, token: str | None, save_token: bool,
                   title: str | None) -> dict[str, Any]:
        repo = self._check(project)
        if not confirm:
            raise BadRequestError("Sending changes to GitHub needs your confirmation (confirm=true)")
        if self.github.store.active_job_for_project(project.id):
            raise ConflictError("Something is still running for this project; send the changes when it has finished")
        if repo.protocol != "https":
            raise BadRequestError("This project was imported with an SSH link. Import it with its https link to send "
                                  "changes back to GitHub.")
        try:
            given = validate_token(token)
        except InvalidRepositoryInput as exc:
            raise BadRequestError(str(exc), details={"reason": "token_invalid"}) from exc
        token = given or self.token(project, repo)
        if not token:
            raise BadRequestError(CONNECT_HELP if self.settings.github_oauth_enabled
                                  else "GitHub needs a token that can write to this repository. " + TOKEN_HELP,
                                  details={"reason": "token_needed"})
        pending = await asyncio.to_thread(self.pending, project)
        if not pending.commits:
            raise BadRequestError("There are no applied changes to send. Apply a change first.",
                                  details={"reason": "nothing_to_send"})
        if given and save_token:
            repo.encrypted_token = self.github.cipher.encrypt(given)
        base_branch = repo.branch or repo.default_branch
        if not base_branch:
            raise ConflictError("The repository's branch is unknown; analyse it again first")
        root = Path(project.path)
        push_url = repo.clone_url
        owner_repo = f"/repos/{repo.owner}/{repo.name}"

        # An open pull request from before gets the new commits (same branch, fast-forward only).
        last = self.latest(repo)
        if last:
            status, data = await self.api.call("GET", f"{owner_repo}/pulls/{last['number']}", token)
            if status == 200 and isinstance(data, dict) and data.get("state") == "open" and not data.get("merged"):
                try:
                    await asyncio.to_thread(self._push, root, push_url, last["branch"], token)
                except GitOperationError as exc:
                    if exc.kind in ("auth", "not_found"):
                        raise self._push_refused(exc) from exc
                    # someone else changed that branch: open a new pull request instead
                else:
                    commit = await asyncio.to_thread(self._git, root, "rev-parse", "HEAD")
                    last.update(commit=commit.strip(), sent_at=_now())
                    repo.pull_requests = [*(repo.pull_requests or [])[:-1], dict(last)]
                    return {**last, "updated": True, "commits": len(pending.commits)}

        branch = validate_branch_name(f"ai-app-builder/changes-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}")
        try:
            await asyncio.to_thread(self._push, root, push_url, branch, token)
        except GitOperationError as exc:
            raise self._push_refused(exc) from exc
        commit = (await asyncio.to_thread(self._git, root, "rev-parse", "HEAD")).strip()
        one = re.sub(r"^AI modification #\d+:\s*", "", pending.commits[0]) if len(pending.commits) == 1 else None
        heading = ((title or "").strip() or one or f"{len(pending.commits)} changes made with AI App Builder")[:200]
        if PREVIEW_TAG not in heading.lower():
            heading = f"{heading} {PREVIEW_TAG}"
        body = ("Changes made with AI App Builder. Please review them before merging.\n\n"
                + "\n".join(f"- {s[:200]}" for s in pending.commits[-50:]))
        status, data = await self.api.call("POST", f"{owner_repo}/pulls", token, {
            "title": heading, "head": branch, "base": base_branch, "body": body})
        branch_url = f"{repo.url}/tree/{branch}"
        if status != 201 or not isinstance(data, dict):
            reason = (data or {}).get("message") if isinstance(data, dict) else None
            logger.warning("Opening the pull request failed (HTTP %s): %s", status, str(reason)[:200])
            raise ConflictError(
                f"Your changes are on GitHub in the branch '{branch}', but the pull request could not be opened. "
                "You can open it on GitHub yourself.",
                details={"reason": "pull_request_failed", "branch": branch, "branch_url": branch_url})
        record = {"number": int(data["number"]), "url": safe_url(data.get("html_url")) or branch_url,
                  "branch": branch, "commit": commit, "title": heading, "sent_at": _now()}
        repo.pull_requests = [*(repo.pull_requests or []), record][-20:]
        return {**record, "updated": False, "commits": len(pending.commits)}

    def _push(self, root: Path, url: str, branch: str, token: str) -> None:
        if not url.startswith("https://"):
            raise GitOperationError("Only https links can be used to send changes", "other")
        self._git(root, "push", "--no-verify", "--porcelain", url, f"HEAD:refs/heads/{branch}", token=token,
                  timeout=self.settings.github_clone_timeout_seconds)

    @staticmethod
    def _push_refused(exc: GitOperationError) -> BadRequestError | ConflictError:
        if exc.kind in ("auth", "not_found"):
            return BadRequestError(CANNOT_WRITE, details={"reason": "token_cannot_write"})
        logger.warning("Sending changes to GitHub failed: %s", exc.message)
        return ConflictError("The changes could not be sent to GitHub. Please try again in a minute.",
                             details={"reason": exc.kind})

    # ---- preview -------------------------------------------------------------------------------
    async def preview(self, project: Project) -> dict[str, Any]:
        repo = self._check(project)
        last = self.latest(repo)
        if not last:
            return {"state": "none", "pull_request": None, "preview_url": None, "message": None}
        token = self.token(project, repo)
        base = f"/repos/{repo.owner}/{repo.name}"
        pr = dict(last, state="open")
        status, data = await self.api.call("GET", f"{base}/pulls/{last['number']}", token)
        if status == 200 and isinstance(data, dict):
            pr["state"] = "merged" if data.get("merged") else data.get("state", "open")
            pr["commit"] = (data.get("head") or {}).get("sha") or last.get("commit")
        elif status in (401, 403, 404):
            return {"state": "unknown", "pull_request": pr, "preview_url": None,
                    "message": "GitHub did not let us read this pull request"
                               + (" (this repository is private: connect your GitHub account)."
                                  if not token else ".")}
        elif status == 0:
            return {"state": "unknown", "pull_request": pr, "preview_url": None,
                    "message": "GitHub could not be reached. Try again in a minute."}

        found = await self._from_deployments(base, token, pr.get("commit"), last["branch"])
        if found is None:
            found = await self._from_comments(base, token, last["number"])
        state, url = found or ("waiting", None)
        message = {
            "waiting": NO_PREVIEW_HELP,
            "building": "The preview is being built. This usually takes a few minutes.",
            "failed": "The hosting service could not build the preview. Open the pull request to see why.",
            "ready": None,
        }[state]
        if pr["state"] != "open" and state != "ready":
            message = "This pull request is " + ("merged." if pr["state"] == "merged" else "closed.")
        return {"state": state, "pull_request": pr, "preview_url": url, "message": message}

    async def _from_deployments(self, base: str, token: str | None, sha: str | None,
                                branch: str) -> tuple[str, str | None] | None:
        deployments: list[dict] = []
        for params in ({"sha": sha} if sha else None, {"ref": branch}):
            if not params:
                continue
            status, data = await self.api.call("GET", f"{base}/deployments", token, params={**params, "per_page": 10})
            if status == 200 and isinstance(data, list) and data:
                deployments = [d for d in data if isinstance(d, dict) and d.get("id")]
                break
        waiting = failed = False
        for deployment in deployments[:5]:
            status, statuses = await self.api.call("GET", f"{base}/deployments/{int(deployment['id'])}/statuses",
                                                   token, params={"per_page": 1})
            if status != 200 or not isinstance(statuses, list) or not statuses:
                waiting = True  # created, nothing reported yet
                continue
            latest = statuses[0] if isinstance(statuses[0], dict) else {}
            state = latest.get("state")
            url = safe_url(latest.get("environment_url")) or safe_url(latest.get("target_url"))
            if state == "success" and url:
                return "ready", url
            if state in WAITING_STATES:
                waiting = True
            elif state in ("failure", "error"):
                failed = True
        if waiting:
            return "building", None
        if failed:
            return "failed", None
        return None

    async def _from_comments(self, base: str, token: str | None, number: int) -> tuple[str, str | None] | None:
        """Older Render setups (and Netlify) post the preview link as a comment from a bot account."""
        status, data = await self.api.call("GET", f"{base}/issues/{number}/comments", token, params={"per_page": 50})
        if status != 200 or not isinstance(data, list):
            return None
        for comment in reversed(data):
            if not isinstance(comment, dict) or (comment.get("user") or {}).get("type") != "Bot":
                continue
            match = PREVIEW_HOSTS.search(str(comment.get("body") or ""))
            if match and safe_url(match.group(0)):
                return "ready", match.group(0)
        return None
