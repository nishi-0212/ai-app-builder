"""Controlled execution of project code: install dependencies, run, test, lint, and AI-assisted debugging.

Request side (API thread): checks ownership-independent rules (project state, one execution per
project, approvals, install state, arguments), picks the backend and records an ``Execution`` plus a
background job. Job side: copy the project into its sandbox workspace, run the command(s) under the
chosen backend's limits, stream output to the job log, parse results and, on failure, analyse which
project files the error points at.

Backends:

* ``docker`` (preferred): hardened container per command, see ``docker_manager``.
* ``host`` (fallback when Docker is unavailable, and only with ``allow_host_execution=true`` on the
  request): the command runs on this computer inside a Windows Job Object (memory, process-count
  and time limits; the whole process tree is killed at the end), in the sandbox copy, with a minimal
  environment (no API keys, tokens or user profile). It has no network or filesystem isolation
  beyond that, which is why it needs explicit consent.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime
import logging
import re
import shlex
import socket
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.config import Settings
from app.core.exceptions import AppError, BadRequestError, ConflictError, NotFoundError
from app.core.logging import redact
from app.core.plain_errors import SOMETHING_WENT_WRONG
from app.core.security import resolve_jwt_secret
from app.database.connection import Database
from app.models._common import utcnow
from app.models.execution import ACTIVE_EXECUTION_STATUSES, Execution
from app.models.jobs import Job
from app.models.modification import Modification
from app.models.project import Project
from app.models.user import User
from app.services.execution.docker_manager import CONTAINER_PREFIX, DockerManager
from app.services.execution.error_analyzer import analyze_failure, debug_prompt
from app.services.execution.process_runner import (
    IS_WINDOWS,
    MEMORY_MESSAGE,
    ProcessResult,
    ProcessSpec,
    run_process,
    server_memory,
)
from app.services.execution.project_detector import Command, Component, detect_components, find_component
from app.services.execution import preview as preview_links
from app.services.execution.sandbox import (
    ExecutionPaths,
    SandboxError,
    base_python,
    component_slug,
    docker_env,
    host_env,
    host_node,
    sync_workspace,
    venv_has_package,
    venv_python,
)
from app.services.execution.test_runner import summarize_results
from app.services.jobs.job_store import INTERRUPTED_MESSAGE, JobStore
from app.services.jobs.runner import JobCancelled, JobContext, JobFailed, JobRunner
from app.utils.file_utils import iter_project_files

logger = logging.getLogger(__name__)

EXECUTABLE_STATUSES = {"generated": ("ready", "validation_failed"), "github": ("ready",)}
MAX_ARGS = 20
MAX_ARG_CHARS = 500
SHELL_META = re.compile(r"[&|<>^`$;\"'\r\n!%(){}*?]")
LOG_EVENT_CHARS = 3900
DEFAULT_PORT = 8100
DEFAULT_PORTS = range(8100, 8200)  # never the backend's own 8000
TOOLS = ("ruff", "pytest")


def render(argv: list[str]) -> str:
    """Readable form of a logical command (placeholders shown as plain tool names)."""
    names = {"{python}": "python", "{python-base}": "python", "{npm}": "npm", "{node}": "node"}
    out = []
    for arg in argv:
        arg = names.get(arg, arg).replace("{venv}", "<venv>").replace("{report}", "<report.xml>")
        bare = arg.replace("<venv>", "").replace("<report.xml>", "")  # our own placeholders stay readable
        out.append(shlex.quote(arg) if arg and not re.fullmatch(r"[\w@%+=:,./{}-]*", bare) else arg)
    return " ".join(out)


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _listening(port: int) -> bool:
    """True once the app answers a web request. Accepting the connection is not enough: Docker's port forwarding
    accepts it before the app inside the container listens, and then drops it."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as conn:
            conn.settimeout(1.5)
            conn.sendall(b"HEAD / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            return bool(conn.recv(1))
    except OSError:
        return False


class ExecutionService:
    def __init__(self, settings: Settings, db: Database, store: JobStore, runner: JobRunner, docker: DockerManager,
                 app_runner: JobRunner | None = None):
        self.settings = settings
        self.db = db
        self.store = store
        self.runner = runner  # setup, tests, checks and short runs
        # Started web apps keep running for up to 30 minutes: they get their own slots, so they never make setup
        # and tests wait.
        self.app_runner = app_runner or runner
        self.docker = docker

    # ================================================================ environment
    def paths(self, project_id: int) -> ExecutionPaths:
        return ExecutionPaths.for_project(self.settings, project_id)

    @staticmethod
    def _check_project(project: Project) -> Path:
        allowed = EXECUTABLE_STATUSES.get(project.project_type, ())
        if project.status not in allowed:
            raise ConflictError(f"The project is '{project.status}'; it can be executed when it is " + " or ".join(allowed))
        root = Path(project.path)
        if not root.is_dir():
            raise ConflictError("The project folder does not exist on disk")
        return root

    def backend_status(self, *, refresh: bool = False) -> dict[str, Any]:
        s = self.settings
        docker = self.docker.status(refresh=refresh) if s.execution_backend != "host" else {
            "installed": None, "available": False, "server_version": None, "error": "not used (EXECUTION_BACKEND=host)"}
        if s.execution_backend != "host" and docker["available"]:
            selected, note = "docker", "Commands run in isolated Docker containers"
        elif s.execution_backend == "docker":
            selected, note = None, "Docker is required (EXECUTION_BACKEND=docker) but not available: " + (docker["error"] or "")
        elif not s.execution_allow_host:
            selected, note = None, "Docker is not available and host execution is disabled (EXECUTION_ALLOW_HOST=false)"
        else:
            selected, note = "host", ("Docker is not available: commands can run on this computer with the restricted "
                                      "host runner if the request sets allow_host_execution=true")
        node, npm = host_node()
        return {"mode": s.execution_backend, "selected": selected, "host_allowed": s.execution_allow_host,
                "requires_host_consent": selected == "host", "note": note, "docker": docker,
                "host_runtimes": {"python": base_python(s), "node": node, "npm_cli": npm},
                "limits": {"memory_mb": s.execution_memory_mb, "cpus": s.execution_cpus,
                           "max_processes": s.execution_pids_limit if selected == "docker" else s.execution_host_max_processes,
                           "run_timeout_seconds": s.execution_run_timeout_seconds,
                           "test_timeout_seconds": s.execution_test_timeout_seconds,
                           "install_timeout_seconds": s.execution_install_timeout_seconds}}

    def choose_backend(self, allow_host: bool) -> str:
        status = self.backend_status()
        if status["selected"] is None:
            raise ConflictError(status["note"])
        if status["selected"] == "host" and not allow_host:
            raise ConflictError(
                "Docker is not available, so this would run the project's code directly on this computer (restricted: "
                "sandbox copy, no credentials in the environment, memory/process/time limits, but no network or "
                "filesystem isolation). Start Docker Desktop, or set allow_host_execution=true to accept this.",
                details={"requires": "allow_host_execution", "docker": status["docker"]})
        return status["selected"]

    def environment(self, project: Project, *, refresh: bool = False) -> dict[str, Any]:
        root = Path(project.path)
        components = detect_components(root) if root.is_dir() else []
        out = []
        for comp in components:
            info = comp.as_dict()
            info["slug"] = component_slug(comp.stack, comp.path)
            info["installed"] = self._installed(project.id, comp, root)
            info["install_preview"] = [render(step.argv) for step in comp.install]
            for command in info["commands"]:
                command["display"] = render(command["argv"])
            out.append(info)
        return {"backend": self.backend_status(refresh=refresh), "components": out}

    # ================================================================ request side
    def _ensure_idle(self, session, project_id: int, *, after_job: str | None = None) -> None:
        """Nothing else may run for the project. ``after_job``: the job that is starting this one as its last step
        (it is still marked running at that moment)."""
        busy = select(Execution.id).where(Execution.project_id == project_id,
                                          Execution.status.in_(ACTIVE_EXECUTION_STATUSES))
        jobs = select(Job.id).where(Job.project_id == project_id, Job.status.in_(("queued", "running")))
        if after_job:
            busy, jobs = busy.where(Execution.job_id != after_job), jobs.where(Job.id != after_job)
        if session.scalar(busy.limit(1)):
            raise ConflictError("An execution is already running for this project; stop it or wait for it to finish")
        if session.scalar(jobs.limit(1)):
            raise ConflictError("A job is already running for this project")

    def _ensure_app_slot(self, session, user: User) -> None:
        """Only so many web apps may run at once (server memory). When they are all taken, say which one at once
        (instead of queueing this start for up to 30 minutes), so the person can stop theirs."""
        limit = self.settings.execution_max_running_apps
        running = [e for e in session.scalars(select(Execution).where(
            Execution.kind == "run", Execution.status.in_(ACTIVE_EXECUTION_STATUSES))) if (e.details or {}).get("server")]
        if len(running) < limit:
            return
        mine = next((e for e in running if e.user_id == user.id), None)
        if mine is not None:
            name = mine.project.name if mine.project is not None else "Another app"
            raise ConflictError(f"{name} is running. Stop it to start this one.",
                                details={"reason": "app_running", "project_id": mine.project_id, "project_name": name,
                                         "execution_id": mine.id})
        raise ConflictError("Someone else's app is running on this server right now, and only "
                            f"{limit} can run at a time. Please try again in a few minutes.",
                            details={"reason": "server_busy"})

    @staticmethod
    def _component(components: list[Component], path: str | None, stack: str | None) -> Component:
        comp = find_component(components, path, stack)
        if comp is None:
            found = ", ".join(f"{c.stack} in '{c.path or '.'}'" for c in components) or "none"
            raise BadRequestError(f"No matching runnable component (detected: {found})",
                                  details={"components": [{"path": c.path, "stack": c.stack} for c in components]})
        return comp

    @staticmethod
    def _validate_args(cmd: Command, args: list[str]) -> list[str]:
        if not args:
            return []
        if not cmd.accepts_args:
            raise BadRequestError(f"'{cmd.key}' does not take extra arguments")
        if len(args) > MAX_ARGS:
            raise BadRequestError(f"At most {MAX_ARGS} arguments are allowed")
        for arg in args:
            if len(arg) > MAX_ARG_CHARS or "\x00" in arg or "\n" in arg or "\r" in arg:
                raise BadRequestError("Arguments must be single lines of at most 500 characters")
            if cmd.argv[0] == "{npm}" and SHELL_META.search(arg):
                raise BadRequestError("Arguments to npm scripts may not contain shell characters such as & | < > ; $ "
                                      "quotes or brackets (npm passes them through a shell)")
        return list(args)

    # Files whose content decides what an install puts in the environment. A change to any of them
    # (for example a fix that adds a package to requirements.txt) makes the recorded install stale.
    LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json", "poetry.lock", "Pipfile.lock", "uv.lock")

    @classmethod
    def manifest_fingerprint(cls, root: Path, comp: Component) -> str:
        base = root / comp.path if comp.path else root
        digest = hashlib.sha256()
        for name in sorted({*comp.manifests, *cls.LOCKFILES}):
            f = base / name
            if f.is_file():
                digest.update(name.encode() + b"\0" + f.read_bytes() + b"\0")
        if getattr(comp, "forgotten", None):  # set up again when more forgotten packages are found
            digest.update(b"forgotten\0" + ",".join(comp.forgotten).encode())
        return digest.hexdigest()

    def _installed(self, project_id: int, comp: Component, root: Path | None = None) -> dict[str, Any] | None:
        """The recorded install of ``comp``, or None when there is none or its dependency files changed since."""
        record = self.paths(project_id).load_state().get("components", {}).get(component_slug(comp.stack, comp.path))
        if not record or root is None:
            return record
        if record.get("manifests_sha"):
            return None if record["manifests_sha"] != self.manifest_fingerprint(root, comp) else record
        # Recorded before fingerprints existed: stale when a dependency file was changed after the install.
        try:
            installed_at = datetime.fromisoformat(record.get("installed_at", "")).timestamp()
        except ValueError:
            return record
        base = root / comp.path if comp.path else root
        for name in {*comp.manifests, *self.LOCKFILES}:
            f = base / name
            if f.is_file() and f.stat().st_mtime > installed_at + 1:
                return None
        return record

    def start(self, session, user: User, project: Project, kind: str, body: Any, *,
              modification_id: int | None = None, after_job: str | None = None) -> tuple[Execution, str]:
        s = self.settings
        root = self._check_project(project)
        self._ensure_idle(session, project.id, after_job=after_job)
        comp = self._component(detect_components(root), body.component, body.stack)
        backend = self.choose_backend(body.allow_host_execution)
        installed = self._installed(project.id, comp, root)
        details: dict[str, Any] = {"component": comp.path, "stack": comp.stack, "backend": backend}

        if kind == "install":
            steps = [list(step.argv) for step in comp.install]
            if comp.stack == "node" and body.allow_install_scripts:
                steps = [[a for a in argv if a != "--ignore-scripts"] for argv in steps]
            preview = [render(argv) for argv in steps]
            if not body.approve:
                raise BadRequestError(
                    "Installing dependencies downloads packages from the internet and runs their code. Review the "
                    "steps and send approve=true to proceed.",
                    details={"steps": preview, "backend": backend, "component": comp.path, "stack": comp.stack})
            timeout = s.execution_install_timeout_seconds
            details.update(steps=steps, network=True, allow_install_scripts=bool(body.allow_install_scripts),
                           manifests_sha=self.manifest_fingerprint(root, comp))
            command_text = " && ".join(preview)
            then_run = getattr(body, "then_run", None)
            if then_run is not None:  # start the app when the setup is done, even if nobody watches the page
                follow = comp.command(then_run.command) if then_run.command else next(
                    (c for c in comp.commands if c.kind == "run" and c.server), None)
                if follow is None or follow.kind != "run":
                    raise BadRequestError("There is no such command to start after the setup")
                if follow.server:
                    self._ensure_app_slot(session, user)  # say now, not after minutes of setup, that it can't start
                details["then_run"] = then_run.model_dump()
        else:
            wanted = kind
            candidates = [c for c in comp.commands if c.kind == wanted]
            cmd = comp.command(body.command) if body.command else (candidates[0] if candidates else None)
            if cmd is None or cmd.kind != wanted:
                available = [c.key for c in candidates]
                raise BadRequestError(f"No {wanted} command" + (f" '{body.command}'" if body.command else "")
                                      + f" for this component (available: {', '.join(available) or 'none'})",
                                      details={"available": available, "notes": comp.notes})
            args = self._validate_args(cmd, list(getattr(body, "args", None) or []))
            if installed and installed.get("backend") != backend:
                raise ConflictError(f"The dependencies were installed for the {installed.get('backend')} runner; install "
                                    f"them again for the {backend} runner (POST /install)")
            if wanted in comp.install_required_for and not installed:
                raise ConflictError("Install the dependencies first (POST /api/projects/{id}/install with approve=true)"
                                    .replace("{id}", str(project.id)), details={"requires": "install"})
            if cmd.needs_tool and not (installed and cmd.needs_tool in installed.get("tools", [])):
                raise ConflictError(f"{cmd.needs_tool} is not installed in this project's environment; run the install "
                                    "step (it installs it)", details={"requires": "install"})
            port = getattr(body, "port", None)
            if port is not None:
                if wanted != "run":
                    raise BadRequestError("A port can only be given for run")
                if not _port_free(port):
                    raise ConflictError(f"Port {port} is already in use on this computer")
            if "{port}" in cmd.argv and port is None:
                port = next((p for p in DEFAULT_PORTS if _port_free(p)), None)
                if port is None:
                    raise ConflictError("No free port found for the server; pass a port")
            default = s.execution_run_timeout_seconds if wanted == "run" else s.execution_test_timeout_seconds
            timeout = min(body.timeout_seconds or default, s.execution_max_run_timeout_seconds)
            argv = cmd.argv + args
            if getattr(body, "preview", False):
                # Opened in the browser through /preview/<token>/ (see preview.py), so it needs a known port.
                if wanted != "run" or not cmd.server:
                    raise BadRequestError("Only a web app can be opened in the browser; this command prints its "
                                          "output instead (start it from the Test it tab)")
                if port is None:
                    port = next((p for p in DEFAULT_PORTS if _port_free(p)), None)
                    if port is None:
                        raise ConflictError("No free port found for the app")
                token = preview_links.make_token(resolve_jwt_secret(s), project.id, user.id, timeout + 600)
                base = preview_links.base_path(token)
                vite = preview_links.is_vite_command(root, comp, cmd.key)
                if vite:  # Vite ignores PORT; --base makes its own URLs carry the preview prefix
                    argv += ([] if "--" in args else ["--"]) + ["--port", "{port}", "--strictPort", "--host", "{host}",
                                                                 "--base", base]
                details.update(preview=True, preview_base=base, preview_keep_prefix=vite)
            if wanted == "run" and cmd.server:
                self._ensure_app_slot(session, user)
            details.update(command_key=cmd.key, argv=argv, args=args, port=port, network=bool(port),
                           server=cmd.server, build_argv=cmd.build,
                           node_env="production" if cmd.production else "development")
            command_text = (render(argv).replace("{port}", str(port))
                            .replace("{host}", "127.0.0.1" if backend == "host" else "0.0.0.0"))
            if details.get("preview_base"):  # the link itself is not shown in logs
                command_text = command_text.replace(details["preview_base"], "/preview/<link>/")
        details["timeout_seconds"] = timeout
        execution = Execution(project_id=project.id, user_id=user.id, kind=kind, backend=backend, component=comp.path,
                              command=command_text, status="queued", details=details, modification_id=modification_id)
        session.add(execution)
        session.flush()
        job_id = self.store.create(user_id=user.id, job_type="execution", project_id=project.id, session=session,
                                   message=f"Queued: {kind} {command_text[:200]}")
        execution.job_id = job_id
        return execution, job_id

    def submit(self, execution_id: int, job_id: str) -> None:
        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            serves = execution is not None and execution.kind == "run" and bool((execution.details or {}).get("server"))
        (self.app_runner if serves else self.runner).submit(job_id, lambda job: self.run(execution_id, job))

    @staticmethod
    def get(session, project_id: int, execution_id: int) -> Execution:
        execution = session.get(Execution, execution_id)
        if execution is None or execution.project_id != project_id:
            raise NotFoundError("Execution not found")
        return execution

    def stop(self, session, project_id: int, execution_id: int) -> Execution:
        execution = self.get(session, project_id, execution_id)
        if execution.status not in ACTIVE_EXECUTION_STATUSES:
            raise ConflictError(f"The execution is already {execution.status}")
        live = bool(execution.job_id) and (self.runner.cancel(execution.job_id) or (
            self.app_runner is not self.runner and self.app_runner.cancel(execution.job_id)))
        if not live:
            execution.status, execution.finished_at = "cancelled", utcnow()
            if execution.job_id:
                self.store.finish(execution.job_id, "cancelled", message="Cancelled")
        return execution

    def recover_interrupted(self) -> int:
        with self.db.session() as session:
            stuck = list(session.scalars(select(Execution).where(Execution.status.in_(ACTIVE_EXECUTION_STATUSES))))
            for execution in stuck:
                execution.status, execution.error, execution.finished_at = "failed", INTERRUPTED_MESSAGE, utcnow()
            backends = {e.backend for e in stuck}
        if "docker" in backends:
            self.docker.remove_leftovers()
        return len(stuck)

    def status(self, session, project: Project) -> dict[str, Any]:
        executions = list(session.scalars(select(Execution).where(Execution.project_id == project.id)
                                          .order_by(Execution.id.desc()).limit(50)))
        active = next((e for e in executions if e.status in ACTIVE_EXECUTION_STATUSES), None)
        latest: dict[str, Execution] = {}
        for e in executions:
            if e.status not in ACTIVE_EXECUTION_STATUSES:
                latest.setdefault(e.kind, e)
        port = (active.details or {}).get("port") if active else None
        listening = _listening(port) if (active and port) else None
        return {"active": active, "listening": listening,
                "url": f"http://127.0.0.1:{port}" if (active and port) else None,
                "preview_url": (active.details or {}).get("preview_base") if (active and port) else None,
                "latest": latest, "backend": self.backend_status()}

    # ================================================================ AI-assisted debugging
    def start_debug(self, session, user: User, project: Project, execution_id: int, modify_body: Any,
                    modification_service: Any) -> tuple[Modification, str]:
        execution = self.get(session, project.id, execution_id)
        if execution.status not in ("failed", "timeout"):
            raise ConflictError(f"Only a failed or timed-out execution can be debugged (this one is {execution.status})")
        if execution.kind == "install":
            raise ConflictError("Installation failures are not code problems the AI can fix; check the log")
        details = execution.details or {}
        attempt = 1
        if execution.modification_id:
            previous = session.get(Modification, execution.modification_id)
            prev_opts = (previous.options or {}) if previous else {}
            if prev_opts.get("origin") == "debug":
                attempt = int(prev_opts.get("attempt", 1)) + 1
        if attempt > self.settings.max_correction_attempts:
            raise ConflictError(f"The limit of {self.settings.max_correction_attempts} AI fix attempts for this failure "
                                "has been reached; fix it manually or ask for a new modification",
                                details={"attempt": attempt, "limit": self.settings.max_correction_attempts})
        analysis = details.get("analysis") or analyze_failure(
            execution.output or "", execution.error or "", project_files=set(), prefixes=[])
        prompt = debug_prompt(kind=execution.kind, command=execution.command, status=execution.status,
                              exit_code=execution.exit_code, analysis=analysis, summary=details.get("results"))
        modify_body.prompt = prompt
        extra = {"origin": "debug", "execution_id": execution.id, "attempt": attempt,
                 "focus_files": [f["path"] for f in analysis.get("files", [])]}
        return modification_service.start(session, user, project, modify_body, extra_options=extra)

    def start_tests_after_apply(self, session, user: User, project: Project, mod: Modification,
                                allow_host: bool, after_job: str | None = None) -> tuple[Execution, str]:
        """Re-run the failing command of a debug fix, or the project's default tests after a modification."""
        opts = mod.options or {}
        source = session.get(Execution, opts["execution_id"]) if opts.get("origin") == "debug" else None

        class Body:  # the same fields the API's request models carry
            pass

        body = Body()
        body.allow_host_execution = allow_host
        body.timeout_seconds = None
        body.port = None
        if source is not None and source.project_id == project.id:
            d = source.details or {}
            body.component, body.stack, body.command = d.get("component"), d.get("stack"), d.get("command_key")
            body.args = d.get("args") or []
            kind = source.kind
            if kind == "run":
                body.timeout_seconds = d.get("timeout_seconds")
        else:
            components = detect_components(Path(project.path))
            comp = next((c for c in components if any(x.kind == "test" for x in c.commands)), None)
            if comp is None:
                raise ConflictError("No test command was detected for this project")
            body.component, body.stack, body.command, body.args = comp.path, comp.stack, None, []
            kind = "test"
        try:
            return self.start(session, user, project, kind, body, modification_id=mod.id, after_job=after_job)
        except ConflictError as exc:
            if exc.details.get("requires") != "install":
                raise
        # The applied change touched the dependency files (or nothing was installed yet): set the project up
        # again first; the check itself starts when the install succeeds (see _continue_after_install).
        # Applying a fix with run_tests is the approval: the same steps the "Run tests" button runs.
        install = Body()
        install.allow_host_execution, install.component, install.stack = allow_host, body.component, body.stack
        install.approve, install.allow_install_scripts, install.timeout_seconds = True, False, None
        execution, job_id = self.start(session, user, project, "install", install, modification_id=mod.id,
                                       after_job=after_job)
        execution.details = {**(execution.details or {}), "then": "tests_after_apply"}
        return execution, job_id

    def _start_after_install(self, execution_id: int, outcome: dict[str, Any]) -> dict[str, Any]:
        """Setup done: start the app it was for. Its ids go into the job result, so a page that is open follows it,
        and a page opened later finds it running."""
        from app.schemas.execution import RunIn

        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            d = execution.details or {}
            user, project = session.get(User, execution.user_id), execution.project
            body = RunIn(component=d.get("component"), stack=d.get("stack"),
                         allow_host_execution=execution.backend == "host", **d["then_run"])
            try:
                run, job_id = self.start(session, user, project, "run", body, after_job=execution.job_id)
            except AppError as exc:
                return {**outcome, "next_error": exc.message, "next_details": exc.details}
            session.flush()
            started = (run.id, job_id)
        self.submit(*started)
        return {**outcome, "next_execution_id": started[0], "next_job_id": started[1]}

    def _continue_after_install(self, execution_id: int, outcome: dict[str, Any]) -> dict[str, Any]:
        """After an install started by a re-check, start that re-check; its ids go into the job result."""
        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            mod = session.get(Modification, execution.modification_id) if execution.modification_id else None
            if mod is None:
                return outcome
            user, project = session.get(User, execution.user_id), execution.project
            try:
                run, job_id = self.start_tests_after_apply(session, user, project, mod,
                                                           execution.backend == "host", after_job=execution.job_id)
            except AppError as exc:
                return {**outcome, "next_error": exc.message}
            session.flush()
            started = (run.id, job_id)
        self.submit(*started)
        return {**outcome, "next_execution_id": started[0], "next_job_id": started[1]}

    # ================================================================ job side
    def _update(self, execution_id: int, **fields: Any) -> None:
        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            for key, value in fields.items():
                setattr(execution, key, value)

    def _load(self, execution_id: int) -> tuple[Execution, Project]:
        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            if execution is None:
                raise NotFoundError("Execution not found")
            return execution, execution.project

    async def run(self, execution_id: int, job: JobContext) -> dict[str, Any]:
        try:
            return await self._run(execution_id, job)
        except (asyncio.CancelledError, JobCancelled):
            self._update(execution_id, status="cancelled", finished_at=utcnow(), error="Cancelled by the user")
            raise
        except JobFailed:
            raise
        except (SandboxError, OSError) as exc:
            logger.warning("Execution %s could not be prepared: %s", execution_id, redact(str(exc)))
            message = "The app could not be prepared to run. Please try again in a minute."
            self._update(execution_id, status="failed", finished_at=utcnow(), error=message)
            raise JobFailed(message, result={"execution_id": execution_id, "status": "failed"}) from None
        except Exception as exc:
            logger.exception("Execution %s crashed", execution_id)
            message = SOMETHING_WENT_WRONG
            self._update(execution_id, status="failed", finished_at=utcnow(), error=message)
            raise JobFailed(message, result={"execution_id": execution_id, "status": "failed"}) from None

    async def _in_thread(self, spec: ProcessSpec, job: JobContext) -> ProcessResult:
        cancel = threading.Event()

        def on_output(stream: str, text: str) -> None:
            prefix = "[stderr] " if stream == "stderr" else ""
            for start in range(0, len(text), LOG_EVENT_CHARS):
                job.log(prefix + text[start:start + LOG_EVENT_CHARS].rstrip("\n"))

        future = asyncio.ensure_future(asyncio.to_thread(run_process, spec, cancel=cancel, on_output=on_output))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            cancel.set()  # kills the process tree; wait so nothing outlives the job
            await asyncio.wait([future])
            raise

    def _resolve(self, argv: list[str], *, backend: str, paths: ExecutionPaths, slug: str, report: str,
                 port: int | None, docker_venv: bool = False) -> list[str]:
        if backend == "host":
            venv = paths.venv("host", slug)
            has_venv = venv_python(venv, windows=IS_WINDOWS).is_file()
            node, npm_cli = host_node()
            tokens = {"{python-base}": base_python(self.settings),
                      "{python}": str(venv_python(venv, windows=IS_WINDOWS)) if has_venv else base_python(self.settings),
                      "{venv}": str(venv), "{node}": node, "{report}": str(paths.reports / report),
                      # on the host a server must listen on loopback only, never on the LAN
                      "{host}": "127.0.0.1"}
        else:
            venv_dir = f"/cache/venvs/{slug}"
            tokens = {"{python-base}": "python", "{python}": f"{venv_dir}/bin/python" if docker_venv else "python",
                      "{venv}": venv_dir, "{node}": "node", "{report}": f"/reports/{report}",
                      # inside the container; the port is published on 127.0.0.1 only
                      "{host}": "0.0.0.0"}
            node = npm_cli = "docker"
        out: list[str] = []
        for arg in argv:
            if arg == "{npm}":
                if backend == "host":
                    if not node or not npm_cli:
                        raise SandboxError("Node.js/npm is not installed on this computer")
                    out += [node, npm_cli]
                else:
                    out.append("npm")
                continue
            if arg == "{node}" and backend == "host" and not node:
                raise SandboxError("Node.js is not installed on this computer")
            for token, value in tokens.items():
                if token in arg:
                    arg = arg.replace(token, value or "")
            out.append(arg.replace("{port}", str(port or DEFAULT_PORT)))
        return out

    def _spec(self, *, execution: Execution, project_id: int, comp_path: str, stack: str, argv: list[str],
              timeout: float, port: int | None, network: bool, step: int, paths: ExecutionPaths,
              docker_venv: bool = False, node_env: str = "development") -> ProcessSpec:
        s = self.settings
        slug = component_slug(stack, comp_path)
        log = paths.logs / f"{execution.id}.log"
        if execution.backend == "host":
            cwd = (paths.work / comp_path) if comp_path else paths.work
            venv = paths.venv("host", slug)
            node, _ = host_node()
            env = host_env(paths, cwd=cwd, venv=venv if venv_python(venv, windows=IS_WINDOWS).is_file() else None,
                           node=node, port=port, node_env=node_env)
            if stack == "node" and (heap := node_heap_mb(server_memory(), s.execution_server_reserve_mb)):
                env["NODE_OPTIONS"] = f"--max-old-space-size={heap}"  # Node stops itself with a clear message
            return ProcessSpec(argv, cwd, env, timeout, memory_mb=s.execution_memory_mb,
                               max_processes=s.execution_host_max_processes, log_path=log,
                               log_max_bytes=s.execution_log_max_bytes, output_max_chars=s.execution_output_max_chars,
                               log_append=step > 0, server_reserve_mb=s.execution_server_reserve_mb or None,
                               lower_priority=True)
        name = f"{CONTAINER_PREFIX}{execution.id}-{step}"
        image = s.execution_docker_python_image if stack == "python" else s.execution_docker_node_image
        venv_dir = f"/cache/venvs/{slug}"
        workdir = "/work" + (f"/{comp_path}" if comp_path else "")
        docker_argv = self.docker.run_argv(
            name=name, image=image, work=paths.work, cache=self.docker.volume_name(project_id, "cache"),
            reports=paths.reports, workdir=workdir, argv=argv,
            env=docker_env(venv=venv_dir if docker_venv else None, port=port, node_env=node_env), network=network,
            port=port,
            volumes=self._docker_volumes(project_id, stack, slug, workdir))
        return ProcessSpec(docker_argv, paths.base, _docker_cli_env(), timeout + 30,
                           log_path=log, log_max_bytes=s.execution_log_max_bytes,
                           output_max_chars=s.execution_output_max_chars, log_append=step > 0,
                           on_kill=lambda: self.docker.kill(name))

    async def _run(self, execution_id: int, job: JobContext) -> dict[str, Any]:
        execution, project = self._load(execution_id)
        d = dict(execution.details or {})
        paths = self.paths(project.id)
        paths.ensure()
        self._update(execution_id, status="running", started_at=utcnow())
        job.progress(5, "Copying the project into the sandbox workspace")
        sync = await asyncio.to_thread(sync_workspace, Path(project.path), paths.work)
        d["sync"] = sync
        job.log(f"Sandbox ready: {sync['files']} files copied; running with the {execution.backend} runner "
                + ("(Docker container)" if execution.backend == "docker" else "(restricted host process)"))
        job.raise_if_cancelled()
        slug = component_slug(d["stack"], d["component"])
        report_name = f"{execution_id}.xml"
        (paths.reports / report_name).unlink(missing_ok=True)
        docker_venv = False
        if execution.backend == "docker":
            image = (self.settings.execution_docker_python_image if d["stack"] == "python"
                     else self.settings.execution_docker_node_image)
            if not await asyncio.to_thread(self.docker.image_present, image):
                job.log(f"Pulling the Docker image {image}")
                pulled = await self._in_thread(ProcessSpec(
                    [self.docker.executable or "docker", "pull", image], paths.base, _docker_cli_env(),
                    self.settings.execution_install_timeout_seconds, log_path=paths.logs / f"{execution_id}.log",
                    output_max_chars=20_000), job)
                if pulled.status != "succeeded":
                    return self._finish(execution_id, d, pulled, f"Pulling {image} failed")
            for volume, _target in [(self.docker.volume_name(project.id, "cache"), "/cache"),
                                    *self._docker_volumes(project.id, d["stack"], slug, "")]:
                await asyncio.to_thread(self.docker.ensure_volume, volume, image)
            installed = self._installed(project.id, _Comp(d["stack"], d["component"]))
            docker_venv = bool(installed and installed.get("backend") == "docker" and d["stack"] == "python"
                               and installed.get("venv"))

        if execution.kind == "install":
            steps: list[list[str]] = [list(a) for a in d["steps"]]
            outputs: list[ProcessResult] = []
            total = len(steps)
            for number, argv in enumerate(steps):
                job.progress(10 + int(85 * number / total), f"Step {number + 1}/{total}: {render(argv)}")
                resolved = self._resolve(argv, backend=execution.backend, paths=paths, slug=slug, report=report_name,
                                         port=None, docker_venv=docker_venv)
                spec = self._spec(execution=execution, project_id=project.id, comp_path=d["component"], stack=d["stack"],
                                  argv=resolved, timeout=d["timeout_seconds"], port=None, network=True, step=number,
                                  paths=paths, docker_venv=docker_venv)
                result = await self._in_thread(spec, job)
                outputs.append(result)
                if result.status != "succeeded":
                    break
                if argv[:3] == ["{python-base}", "-m", "venv"]:
                    docker_venv = True  # later steps install into the new environment
            merged = _merge(outputs, steps)
            if merged.status == "succeeded":
                tools = await self._installed_tools(execution, project.id, d, slug, paths, job)
                self._record_install(project.id, execution, d, slug, paths, tools)
            outcome = self._finish(execution_id, d, merged, "Install failed" if merged.status != "succeeded" else None)
            if d.get("then") == "tests_after_apply":
                outcome = self._continue_after_install(execution_id, outcome)
            elif d.get("then_run") and merged.status == "succeeded":  # a failed setup starts nothing
                outcome = self._start_after_install(execution_id, outcome)
            return outcome

        node_env = d.get("node_env") or "development"
        step = 0
        if d.get("build_argv"):  # e.g. "next start" serves what "npm run build" made: build it first, every time
            d["phase"] = "building"
            self._update(execution_id, details=dict(d))
            job.progress(8, "Building the app")
            job.log(f"Building the app first: {render(d['build_argv'])} (NODE_ENV={node_env})")
            build = self._spec(execution=execution, project_id=project.id, comp_path=d["component"], stack=d["stack"],
                               argv=self._resolve(d["build_argv"], backend=execution.backend, paths=paths, slug=slug,
                                                  report=report_name, port=None, docker_venv=docker_venv),
                               timeout=self.settings.execution_install_timeout_seconds, port=None, network=True,
                               step=step, paths=paths, docker_venv=docker_venv, node_env=node_env)
            built = await self._in_thread(build, job)
            if built.status != "succeeded":
                d["build_failed"] = True
                return self._finish(execution_id, d, built, "The app could not be built")
            step = 1
            d["phase"] = "starting"
            self._update(execution_id, details=dict(d))
            job.raise_if_cancelled()
        job.progress(10, f"Running: {execution.command}")
        resolved = self._resolve(d["argv"], backend=execution.backend, paths=paths, slug=slug, report=report_name,
                                 port=d.get("port"), docker_venv=docker_venv)
        spec = self._spec(execution=execution, project_id=project.id, comp_path=d["component"], stack=d["stack"],
                          argv=resolved, timeout=d["timeout_seconds"], port=d.get("port"), network=bool(d.get("network")),
                          step=step, paths=paths, docker_venv=docker_venv, node_env=node_env)
        if d.get("port"):
            job.log(f"The application gets PORT={d['port']}; while it runs, open it with the Open button"
                    if d.get("preview") else
                    f"The application gets PORT={d['port']}; while it runs, open http://127.0.0.1:{d['port']}")
        result = await self._in_thread(spec, job)
        results = summarize_results(execution.kind, result.stdout, result.stderr, paths.reports / report_name)
        if results is not None:
            d["results"] = results
        if result.status in ("failed", "timeout"):
            files = {rel for rel, _ in iter_project_files(Path(project.path), max_files=20_000)}
            d["analysis"] = analyze_failure(result.stdout, result.stderr, project_files=files,
                                            prefixes=[str(paths.work), "/work"], component=d["component"],
                                            results=results)
        return self._finish(execution_id, d, result, None)

    def _docker_volumes(self, project_id: int, stack: str, slug: str, workdir: str) -> list[tuple[str, str]]:
        """node_modules lives in a named volume (fast installs; the host copy stays free of Linux binaries)."""
        if stack != "node":
            return []
        return [(self.docker.volume_name(project_id, f"nm-{slug}"), f"{workdir or '/work'}/node_modules")]

    async def _installed_tools(self, execution: Execution, project_id: int, d: dict[str, Any], slug: str,
                               paths: ExecutionPaths, job: JobContext) -> list[str]:
        if d["stack"] != "python":
            return []
        if execution.backend == "host":
            return [t for t in TOOLS if venv_has_package(paths.venv("host", slug), t)]
        probe = ["/cache/venvs/" + slug + "/bin/python", "-c",
                 "import importlib.util as u; print(' '.join(t for t in %r if u.find_spec(t)))" % (TOOLS,)]
        spec = self._spec(execution=execution, project_id=project_id, comp_path=d["component"], stack="python",
                          argv=probe, timeout=60, port=None, network=False, step=99, paths=paths, docker_venv=True)
        spec.log_path = None
        result = await self._in_thread(spec, job)
        return [t for t in result.stdout.split() if t in TOOLS]

    def _record_install(self, project_id: int, execution: Execution, d: dict[str, Any], slug: str,
                        paths: ExecutionPaths, tools: list[str]) -> None:
        state = paths.load_state()
        state.setdefault("components", {})[slug] = {
            "backend": execution.backend, "installed_at": utcnow().isoformat(), "execution_id": execution.id,
            "tools": tools, "venv": d["stack"] == "python", "manifests_sha": d.get("manifests_sha")}
        paths.save_state(state)

    def _finish(self, execution_id: int, d: dict[str, Any], result: ProcessResult, failure: str | None) -> dict[str, Any]:
        said = f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
        if (result.limits or {}).get("stopped_for_memory") or "JavaScript heap out of memory" in said \
                or "Reached heap limit" in said:
            d["out_of_memory"] = True
            failure = MEMORY_MESSAGE
        status = {"succeeded": "succeeded", "failed": "failed", "timeout": "timeout", "cancelled": "cancelled",
                  "error": "failed"}[result.status]
        d.update(limits=result.limits, peak_memory_mb=result.peak_memory_mb, truncated=result.truncated)
        error_text = result.stderr or None
        if result.error:
            error_text = result.error + ("\n" + result.stderr if result.stderr else "")
        if status == "timeout":
            error_text = f"Stopped after the {d['timeout_seconds']} s time limit.\n" + (result.stderr or "")
        with self.db.session() as session:
            execution = session.get(Execution, execution_id)
            execution.status = status
            execution.exit_code = result.exit_code
            execution.output = result.stdout
            execution.error = error_text
            execution.duration_ms = result.duration_ms
            execution.finished_at = utcnow()
            execution.details = d
            if execution.modification_id and execution.kind in ("test", "lint", "run"):
                mod = session.get(Modification, execution.modification_id)
                if mod is not None:
                    mod.execution_status = "passed" if status == "succeeded" else "failed"
            summary = (d.get("results") or {}).get("summary")
        outcome = {"execution_id": execution_id, "status": status, "exit_code": result.exit_code,
                   "duration_ms": result.duration_ms, "summary": summary}
        if status == "cancelled":
            raise JobCancelled()
        if status != "succeeded":
            what = failure or {"timeout": f"Timed out after {d['timeout_seconds']} s"}.get(status) or (
                f"Exited with code {result.exit_code}" if result.exit_code is not None else (result.error or "Failed"))
            if summary:
                what += f" ({summary['failed']} failed, {summary['errors']} errors, {summary['passed']} passed)"
            raise JobFailed(what, result=outcome)
        return outcome


def node_heap_mb(memory: tuple[int, int] | None, reserve_mb: int) -> int | None:
    """A heap size for Node.js that fits in what this server has left, or None when unknown or plenty.

    ``next build`` and similar tools start several Node processes; capping each one's heap makes a too-big build
    stop with "JavaScript heap out of memory" instead of using up the whole server."""
    if memory is None:
        return None
    limit, used = memory
    free_mb = (limit - used) // (1024 * 1024) - reserve_mb
    if free_mb >= 4096:
        return None
    return max(128, int(free_mb * 0.6))


class _Comp:
    """The two fields ``_installed`` needs, from an execution's recorded details."""

    def __init__(self, stack: str, path: str):
        self.stack, self.path = stack, path


def _docker_cli_env() -> dict[str, str]:
    """The Docker CLI itself needs the user's environment (to find Docker Desktop); containers do not get it."""
    import os

    keep = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
            "PROGRAMDATA", "PROGRAMFILES", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "COMSPEC", "SYSTEMDRIVE")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _merge(results: list[ProcessResult], steps: list[list[str]]) -> ProcessResult:
    last = results[-1]
    stdout = "".join(f"$ {render(steps[i])}\n{r.stdout}" for i, r in enumerate(results))
    stderr = "".join(f"$ {render(steps[i])}\n{r.stderr}" for i, r in enumerate(results) if r.stderr.strip())
    peak = max((r.peak_memory_mb or 0 for r in results), default=0) or None
    return ProcessResult(last.status, last.exit_code, stdout, stderr, sum(r.duration_ms for r in results),
                         truncated=any(r.truncated for r in results), peak_memory_mb=peak, limits=last.limits,
                         error=last.error)
