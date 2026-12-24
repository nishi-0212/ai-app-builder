"""Execution, testing and AI-assisted debugging: request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.modification import ModifyOut


class _Target(BaseModel):
    component: str | None = Field(default=None, max_length=255,
                                  description="Folder of the component ('' = project root); default: the root one")
    stack: Literal["python", "node"] | None = Field(default=None, description="When a folder has both")
    allow_host_execution: bool = Field(
        default=False, description="Accept running on this computer with the restricted host runner when Docker "
                                   "is not available")


class ThenRun(BaseModel):
    """What to start when the setup has finished (the server starts it, whether or not a page is open)."""
    command: str | None = Field(default=None, max_length=200, description="Command key; default: the web app")
    args: list[str] = Field(default_factory=list, max_length=20)
    timeout_seconds: int | None = Field(default=None, ge=1, le=86_400)
    preview: bool = False


class InstallIn(_Target):
    approve: bool = Field(default=False, description="Explicit approval: install downloads and runs package code")
    allow_install_scripts: bool = Field(
        default=False, description="npm only: also run packages' install scripts (off by default)")
    then_run: ThenRun | None = Field(default=None, description="Start this when the setup succeeds")


class RunIn(_Target):
    command: str | None = Field(default=None, max_length=200, description="Command key from GET /environment")
    args: list[str] = Field(default_factory=list, max_length=20)
    timeout_seconds: int | None = Field(default=None, ge=1, le=86_400)
    port: int | None = Field(default=None, ge=1024, le=65_535,
                             description="For servers: port to give the app (published on 127.0.0.1 only)")
    preview: bool = Field(default=False, description="Web apps: open it in the browser through a /preview/ link")


class TestIn(_Target):
    kind: Literal["test", "lint"] = "test"
    command: str | None = Field(default=None, max_length=200)
    args: list[str] = Field(default_factory=list, max_length=20)
    timeout_seconds: int | None = Field(default=None, ge=1, le=86_400)


class DebugIn(BaseModel):
    execution_id: int
    provider: str | None = None
    model: str | None = None
    local_only: bool = False


class ExecutionSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    kind: str
    status: str
    backend: str | None
    component: str
    command: str
    exit_code: int | None
    duration_ms: int | None
    job_id: str | None
    modification_id: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    phase: str | None = None  # "building" while a web app is built before it starts


class ExecutionOut(ExecutionSummaryOut):
    output: str | None
    error: str | None
    details: dict[str, Any] | None


class ExecutionStartOut(BaseModel):
    execution: ExecutionSummaryOut
    job_id: str
    events_url: str


class ExecutionStatusOut(BaseModel):
    active: ExecutionSummaryOut | None
    listening: bool | None = Field(description="For a running server with a port: does it accept connections")
    url: str | None
    preview_url: str | None = Field(default=None, description="Link that opens the running app in the browser")
    latest: dict[str, ExecutionSummaryOut]
    backend: dict[str, Any]


class EnvironmentOut(BaseModel):
    backend: dict[str, Any]
    components: list[dict[str, Any]]


class DebugOut(ModifyOut):
    attempt: int
    max_attempts: int
