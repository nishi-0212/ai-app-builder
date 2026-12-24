from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, SecretStr

from app.schemas.project import ProjectOut


class GitHubConnectIn(BaseModel):
    repository_url: str = Field(description="https://github.com/<owner>/<repo>, or git@github.com:<owner>/<repo>.git")
    branch: str | None = Field(default=None, max_length=255, description="Branch to clone (default branch if omitted)")
    token: SecretStr | None = Field(
        default=None, description="GitHub personal access token for private repositories (https only). Never returned."
    )
    save_token: bool = Field(
        default=False, description="Keep the token, encrypted, for later remote checks. Otherwise it is discarded."
    )
    name: str | None = Field(default=None, min_length=1, max_length=120)
    allow_external_ai: bool = Field(
        default=False,
        description="Consent to send this repository's analysis to cloud AI providers. Without it, a private "
        "repository is processed by local AI (Ollama) only.",
    )
    local_only: bool = Field(default=False, description="Use only local AI for this project, even if public")
    ai_summary: bool = Field(default=True, description="Ask the AI for a narrative summary after analysis")


class ReanalyzeIn(BaseModel):
    ai_summary: bool = True


class GitHubConnectOut(BaseModel):
    project: ProjectOut
    job_id: str
    events_url: str


class RepositoryOut(BaseModel):
    owner: str
    name: str
    url: str
    clone_url: str
    protocol: str
    default_branch: str | None
    branch: str | None
    branches: list[str]
    is_private: bool | None
    description: str | None
    head_commit: str | None
    disk_bytes: int | None
    file_count: int | None
    cloned_at: datetime | None
    analyzed_at: datetime | None
    token_saved: bool
    external_ai_allowed: bool
    last_error: str | None


class GitHubStatusOut(BaseModel):
    project: ProjectOut
    repository: RepositoryOut
    active_job_id: str | None
    head: dict[str, Any] | None
    working_tree: dict[str, Any] | None
    recent_commits: list[dict[str, Any]]
    remote: dict[str, Any] | None = None


class StructureNode(BaseModel):
    name: str
    path: str
    type: str  # dir | file
    size: int = 0
    files: int | None = None
    language: str | None = None
    category: str | None = None
    lines: int | None = None
    truncated: bool = False
    children: list[StructureNode] | None = None


class GitHubStructureOut(BaseModel):
    root: StructureNode
    total_files: int
    by_category: dict[str, int]
    by_language: dict[str, int]


class GitHubSummaryOut(BaseModel):
    repository: RepositoryOut
    analysis: dict[str, Any] | None
    ai_summary: dict[str, Any] | None
    ai_summary_error: str | None


class CodeFileOut(BaseModel):
    path: str
    language: str
    category: str
    size: int
    lines: int | None
    parse_status: str
    symbols: list[dict[str, Any]]
    imports: list[str]
    facts: dict[str, Any] | None


class ComponentNote(BaseModel):
    name: str
    description: str


class CodebaseNarrative(BaseModel):
    """AI output contract for the narrative summary."""

    purpose: str = Field(description="What the application does, for whom")
    architecture: str = Field(description="How the main parts fit together")
    main_components: list[ComponentNote] = Field(default_factory=list, max_length=15)
    how_to_run: list[str] = Field(default_factory=list, description="Likely commands, only if supported by the data")
    notable_points: list[str] = Field(default_factory=list, max_length=10)


class SendChangesIn(BaseModel):
    confirm: bool = Field(default=False, description="Must be true: nothing is sent to GitHub without it")
    token: SecretStr | None = Field(default=None, description="Token that can write to the repository. Never returned.")
    save_token: bool = Field(default=False, description="Keep the token, encrypted, for the next send and previews")
    title: str | None = Field(default=None, max_length=200)


class PullRequestOut(BaseModel):
    number: int
    url: str
    branch: str
    commit: str | None = None
    title: str
    sent_at: str | None = None
    state: str | None = None  # open | closed | merged (from GitHub, when asked)


class SendChangesOut(PullRequestOut):
    updated: bool  # True: an open pull request got the new changes
    commits: int


class GitHubAccountOut(BaseModel):
    available: bool  # "Connect GitHub" is set up on this server
    connected: bool
    login: str | None = None
    connected_at: datetime | None = None


class ConnectStartOut(BaseModel):
    url: str  # GitHub's "Authorize" page


class SendStatusOut(BaseModel):
    changes: list[str]  # what would be sent, oldest first
    token_saved: bool
    account_connected: bool = False  # the person's GitHub account is connected (used when no token is saved)
    account_login: str | None = None
    connect_available: bool = False
    can_send: bool
    reason: str | None = None
    pull_request: PullRequestOut | None = None


class PreviewOut(BaseModel):
    state: str  # none | waiting | building | ready | failed | unknown
    preview_url: str | None
    pull_request: PullRequestOut | None
    message: str | None
