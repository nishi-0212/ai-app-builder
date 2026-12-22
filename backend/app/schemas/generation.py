"""Schemas for the generation pipeline.

Two groups:

* **AI output contracts** (``RequirementAnalysis``, ``ArchitecturePlan``,
  ``FileManifest``): the JSON each stage must return. Their validators are the
  first line of defence against unsafe output: invalid paths or non-registry
  dependency sources fail validation, and the provider manager's repair loop
  sends the error back to the model.
* **Validation report** produced by the static validator.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.utils.file_utils import UnsafePathError, normalize_relative_path

# ---- stage 1: requirement analysis ------------------------------------------------------


class Ambiguity(BaseModel):
    question: str = Field(description="A question for the user about something unclear in the request")
    reason: str = Field(default="", description="Why the answer changes the application")
    assumed_default: str = Field(default="", description="What will be assumed if the user does not answer")
    essential: bool = Field(
        default=False,
        description="True only if no sensible default exists and a wrong guess would make the app useless",
    )


class RequirementAnalysis(BaseModel):
    is_software_request: bool = Field(description="False if the prompt is not a request to build software")
    rejection_reason: str | None = Field(default=None, description="Why the request cannot be built, if it cannot")
    app_name: str = Field(default="", max_length=80, description="Short name for the application")
    category: str = Field(default="", description="e.g. web application, REST API, CLI tool, static website")
    summary: str = Field(default="", description="Two or three sentences describing the application")
    functional_requirements: list[str] = Field(default_factory=list)
    non_functional_requirements: list[str] = Field(default_factory=list)
    ambiguities: list[Ambiguity] = Field(default_factory=list, max_length=10)

    @field_validator("functional_requirements")
    @classmethod
    def _need_requirements(cls, value: list[str]) -> list[str]:
        return [v.strip() for v in value if v and v.strip()][:40]


# ---- stage 2: architecture ---------------------------------------------------------------

_PY_REQUIREMENT = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9_,.\- ]+\])?"
    r"(\s*(==|>=|<=|~=|!=|>|<|===)\s*[A-Za-z0-9.*+!_-]+(\s*,\s*(==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9.*+!_-]+)*)?$"
)
_NODE_PACKAGE = re.compile(r"^(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
_NODE_VERSION = re.compile(r"^[\^~<>=]*\s*[0-9xX*][0-9A-Za-z.*+\- ]*$|^latest$")


def check_python_requirement(spec: str) -> str:
    """Accept PyPI requirement specifiers only: no URLs, paths, VCS or pip options."""
    spec = spec.strip()
    if not _PY_REQUIREMENT.match(spec):
        raise ValueError(f"'{spec}' is not a plain PyPI requirement (name[extras] with optional version)")
    return spec


def check_node_dependency(name: str, version: str = "latest") -> None:
    """Accept npm registry packages only: no git, file:, link: or URL sources."""
    if not _NODE_PACKAGE.match(name):
        raise ValueError(f"'{name}' is not a valid npm package name")
    if not _NODE_VERSION.match(version.strip()):
        raise ValueError(f"'{name}@{version}' must use a registry version range (no git, file: or URL sources)")


class TechStack(BaseModel):
    language: Literal["python", "javascript", "typescript", "html"] = Field(
        description="Primary language. Only python, javascript, typescript or html (static site) are supported"
    )
    backend: str | None = Field(default=None, description="e.g. FastAPI, Flask, Express, or null")
    frontend: str | None = Field(default=None, description="e.g. React + Vite, plain HTML/CSS/JS, or null")
    database: str | None = Field(default=None, description="e.g. SQLite, JSON file, or null")
    testing: str | None = Field(default=None, description="e.g. pytest, vitest, node:test, or null")
    other: list[str] = Field(default_factory=list)

    @field_validator("language", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class Module(BaseModel):
    name: str
    responsibility: str = ""


class ColumnSpec(BaseModel):
    name: str
    type: str
    constraints: str = ""


class TableSpec(BaseModel):
    name: str
    columns: list[ColumnSpec] = Field(default_factory=list)


class EndpointSpec(BaseModel):
    method: str
    path: str
    description: str = ""


class Dependencies(BaseModel):
    python: list[str] = Field(default_factory=list, description="PyPI requirement specifiers, e.g. 'fastapi>=0.110'")
    node: dict[str, str] = Field(default_factory=dict, description="npm package name -> version range")
    node_dev: dict[str, str] = Field(default_factory=dict, description="npm devDependencies")

    @field_validator("python")
    @classmethod
    def _python(cls, value: list[str]) -> list[str]:
        return [check_python_requirement(v) for v in value if v.strip()]

    @field_validator("node", "node_dev")
    @classmethod
    def _node(cls, value: dict[str, str]) -> dict[str, str]:
        for name, version in value.items():
            check_node_dependency(name, version)
        return value


class ArchitecturePlan(BaseModel):
    technical_specification: str = Field(description="Concise technical specification of the application")
    stack: TechStack
    architecture_overview: str = Field(description="How the parts fit together")
    backend_modules: list[Module] = Field(default_factory=list)
    frontend_modules: list[Module] = Field(default_factory=list)
    database_schema: list[TableSpec] = Field(default_factory=list)
    api_endpoints: list[EndpointSpec] = Field(default_factory=list)
    dependencies: Dependencies = Field(default_factory=Dependencies)
    run_instructions: list[str] = Field(default_factory=list, description="Exact commands to install and run")
    test_instructions: list[str] = Field(default_factory=list, description="Exact commands to run the tests")


# ---- stage 3: file manifest ----------------------------------------------------------------


class PlannedFile(BaseModel):
    path: str = Field(description="Relative path using forward slashes, e.g. 'app/main.py'")
    file_type: str = Field(description="e.g. python, javascript, html, css, json, markdown, text")
    purpose: str = Field(description="What this file contains and why it exists")
    depends_on: list[str] = Field(default_factory=list, description="Paths of other planned files this file uses")
    generation_order: int = Field(default=0, description="Lower numbers are generated first")

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        try:
            return normalize_relative_path(value)
        except UnsafePathError as exc:
            raise ValueError(f"unsafe path '{value}': {exc}") from exc

    @field_validator("depends_on")
    @classmethod
    def _deps(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            try:
                cleaned.append(normalize_relative_path(item))
            except UnsafePathError:
                continue  # e.g. an external package name; dropped, not an error
        return cleaned


class FileManifest(BaseModel):
    files: list[PlannedFile] = Field(min_length=1)
    entry_point: str = Field(description="Path of the file that starts the application")

    @field_validator("entry_point")
    @classmethod
    def _entry(cls, value: str) -> str:
        try:
            return normalize_relative_path(value)
        except UnsafePathError as exc:
            raise ValueError(f"unsafe entry_point '{value}': {exc}") from exc


# ---- validation report -------------------------------------------------------------------------

CheckStatus = Literal["passed", "failed", "warning", "skipped"]


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    check: str
    file: str | None = None
    line: int | None = None
    message: str


class ValidationCheck(BaseModel):
    name: str
    status: CheckStatus
    detail: str = ""


class TestDiscovery(BaseModel):
    detected: list[str] = Field(default_factory=list)
    framework: str | None = None
    executed: bool = False
    note: str = ""


class ValidationReport(BaseModel):
    status: Literal["passed", "passed_with_warnings", "failed"]
    files_checked: int
    checks: list[ValidationCheck]
    issues: list[ValidationIssue]
    tests: TestDiscovery

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]
