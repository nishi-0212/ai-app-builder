"""Minimal GitHub REST client: repository metadata before cloning.

Used to learn visibility (private/public), the default branch and the size, so
oversized repositories are refused before any download and private code is
protected by default. Unauthenticated calls are limited to 60/hour by GitHub,
so a rate-limited answer is treated as "metadata unknown", not as a failure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings
from app.services.github.repo_url import RepoRef

USER_AGENT = "local-ai-app-builder"


class RepositoryAccessError(Exception):
    """The repository does not exist or the credentials cannot read it."""


@dataclass
class RepoMetadata:
    private: bool
    default_branch: str | None
    size_kb: int | None
    description: str | None
    archived: bool
    primary_language: str | None


class GitHubAPI:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    async def repository(self, ref: RepoRef, token: str | None) -> RepoMetadata | None:
        """Metadata, or None if GitHub could not be asked (rate limit, outage, network)."""
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"{self.settings.github_api_base_url.rstrip('/')}/repos/{ref.owner}/{ref.name}"
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=self.settings.github_api_timeout_seconds, follow_redirects=True
            ) as client:
                response = await client.get(url, headers=headers)
        except httpx.HTTPError:
            return None
        if response.status_code == 200:
            data = response.json()
            return RepoMetadata(
                private=bool(data.get("private")),
                default_branch=data.get("default_branch"),
                size_kb=data.get("size"),
                description=(data.get("description") or None),
                archived=bool(data.get("archived")),
                primary_language=data.get("language"),
            )
        if response.status_code == 401:
            raise RepositoryAccessError("GitHub did not accept your sign-in. Connect your GitHub account again.")
        if response.status_code == 404:
            if token:
                raise RepositoryAccessError(
                    f"{ref.full_name} was not found, or your GitHub account can't see it. Check the link."
                )
            raise RepositoryAccessError(
                f"{ref.full_name} was not found. Check the link. If it is private, connect your GitHub account first."
            )
        return None  # 403 rate limit, 5xx, ...: continue with git's own checks

    async def call(self, method: str, path: str, token: str | None, body: dict | None = None,
                   params: dict | None = None) -> tuple[int, Any]:
        """Any REST call: (HTTP status, JSON body or None). Status 0 when GitHub could not be reached."""
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"{self.settings.github_api_base_url.rstrip('/')}{path}"
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.settings.github_api_timeout_seconds,
                                         follow_redirects=True) as client:
                response = await client.request(method, url, headers=headers, json=body, params=params)
        except httpx.HTTPError:
            return 0, None
        try:
            data = response.json()
        except ValueError:
            data = None
        return response.status_code, data
