"""Code modification: the AI planning contract and the API shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------- AI output contract


class PlannedChange(BaseModel):
    path: str = Field(description="Repository-relative path, forward slashes")
    action: Literal["create", "modify", "delete"]
    description: str = Field(description="What changes in this file and why, specific enough to implement")


class ModificationPlan(BaseModel):
    is_code_change_request: bool = Field(
        description="false if the request is not a change to this codebase (then explain in rejection_reason)")
    rejection_reason: str | None = None
    summary: str = Field(default="", description=(
        "One or two plain sentences for someone who does not program: what they will see or what will work "
        "differently. No code names, file names or programming words (put those in approach)"))
    approach: str = Field(default="", description="How the change fits the existing architecture")
    conventions: list[str] = Field(default_factory=list, max_length=12,
                                   description="Existing patterns/naming the change must follow")
    files_to_read: list[str] = Field(default_factory=list, max_length=10,
                                     description="Existing files you must see in full before planning precisely")
    changes: list[PlannedChange] = Field(default_factory=list, max_length=40)
    new_dependencies: list[str] = Field(default_factory=list, max_length=10)
    tests: list[str] = Field(default_factory=list, max_length=15,
                             description="Existing tests affected, and tests to add or update")
    risks: list[str] = Field(default_factory=list, max_length=10)
    assumptions: list[str] = Field(default_factory=list, max_length=10)


# ---------------------------------------------------------------- API


class ModifyIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000, description="What to change, in plain language")
    provider: str | None = Field(default=None, description="Preferred AI provider (falls back to others)")
    model: str | None = None
    local_only: bool = Field(default=False, description="Use only local AI (Ollama) for this request")


class ApplyIn(BaseModel):
    modification_id: int
    approve_deletions: bool = Field(default=False, description="Required when the proposal deletes files")
    approve_replacements: bool = Field(
        default=False, description="Required when the proposal rewrites most of an existing file")
    accept_validation_errors: bool = Field(
        default=False, description="Apply even though validation still reports errors")
    run_tests: bool = Field(
        default=False, description="After applying, run the tests (for an AI debugging fix: re-run the failing command)")
    allow_host_execution: bool = Field(
        default=False, description="With run_tests: accept the restricted host runner when Docker is not available")


class ModificationRef(BaseModel):
    modification_id: int


class FileChangeOut(BaseModel):
    path: str
    action: Literal["create", "modify", "delete"]
    description: str
    additions: int
    deletions: int
    flags: list[str]
    diff: str


class ModificationSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    prompt: str
    approval_status: str
    stage: str
    summary: str | None
    changed_files: list[str] | None
    job_id: str | None
    error: str | None
    applied_commit: str | None
    created_at: datetime
    updated_at: datetime


class ModificationOut(ModificationSummaryOut):
    plan: dict[str, Any] | None
    context: dict[str, Any] | None
    files: list[FileChangeOut]
    validation: dict[str, Any] | None
    warnings: list[str]
    requires: list[str] = Field(description="Approvals the apply request must include")
    execution_status: str
    branch: str | None
    base_commit: str | None
    checkpoint_commit: str | None
    revert_commit: str | None
    correction_attempts: int
    ai_requests: int
    applied_at: datetime | None
    reverted_at: datetime | None
    options: dict[str, Any] | None = Field(
        default=None, description="Provider choice and, for AI debugging fixes, origin/execution_id/attempt")


class ModifyOut(BaseModel):
    modification: ModificationSummaryOut
    job_id: str
    events_url: str


class TestReport(BaseModel):
    identified: list[str] = Field(description="Existing test files related to the change")
    suggested: list[str] = Field(default_factory=list, description="The AI's notes on tests to add or update")
    executed: bool
    note: str
    execution_id: int | None = Field(default=None, description="With run_tests: the test execution that was started")
    job_id: str | None = None
    error: str | None = Field(default=None, description="With run_tests: why the tests could not be started")


class ApplyOut(BaseModel):
    modification: ModificationOut
    commit: str
    checkpoint_commit: str
    checkpoint_tag: str | None
    tests: TestReport


class CommitFileOut(BaseModel):
    path: str
    additions: int | None
    deletions: int | None


class CommitOut(BaseModel):
    commit: str
    author: str
    committed_at: str
    summary: str
    files: list[CommitFileOut]
    modification_id: int | None = None


class HistoryOut(BaseModel):
    branch: str | None
    head: str | None
    working_tree: dict[str, Any] | None
    commits: list[CommitOut]
    modifications: list[ModificationSummaryOut]
