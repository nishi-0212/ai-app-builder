"""The execution workspace of a project, and the environment its commands get.

Project code never runs in the project folder itself. Before every command the project's files are
copied into ``workspaces/execution/p<id>/work`` (git internals, caches, virtual environments and
links are skipped), so whatever the code does to its files cannot touch the real project or its git
history. Installed packages live outside the copy (``venvs/``) or are preserved across syncs
(``node_modules``), so they survive the re-copy.

Layout of ``workspaces/execution/p<id>/``::

    work/            copy of the project (re-synced before each command)
    reports/         machine-readable test reports
    logs/            full log of each execution (capped)
    host/            host runner: venvs/, home/, tmp/, npm-cache/
    (Docker runner: venvs and caches in the named volume aiab-<instance>-p<id>-cache, mounted at /cache;
     node_modules in aiab-<instance>-p<id>-nm-<component> volumes)
    state.json       what was installed, by which backend, when
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.utils.file_utils import UnsafePathError

SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache",
                       ".ruff_cache", ".tox", "htmlcov", ".next", ".nuxt", ".parcel-cache", ".turbo", ".svelte-kit"})
PRESERVED_DIRS = frozenset({"node_modules"})
MAX_SYNC_FILES = 20_000
MAX_SYNC_BYTES = 500 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
SAFE_ENV_FROM_HOST = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                      "OS", "SYSTEMDRIVE", "LANG", "TZ")


class SandboxError(Exception):
    pass


def component_slug(stack: str, path: str) -> str:
    return f"{stack}-{re.sub(r'[^A-Za-z0-9]+', '_', path).strip('_') or 'root'}"


@dataclass
class ExecutionPaths:
    base: Path

    @classmethod
    def for_project(cls, settings: Settings, project_id: int) -> ExecutionPaths:
        return cls((settings.execution_dir / f"p{project_id}").resolve())

    @property
    def work(self) -> Path:
        return self.base / "work"

    @property
    def reports(self) -> Path:
        return self.base / "reports"

    @property
    def logs(self) -> Path:
        return self.base / "logs"

    @property
    def host(self) -> Path:
        return self.base / "host"

    @property
    def docker(self) -> Path:
        return self.base / "docker"

    def venv(self, backend: str, slug: str) -> Path:
        return (self.host if backend == "host" else self.docker) / "venvs" / slug

    def ensure(self) -> None:
        for folder in (self.work, self.reports, self.logs, self.host / "home", self.host / "tmp",
                       self.host / "npm-cache", self.docker / "venvs", self.docker / "npm-cache"):
            folder.mkdir(parents=True, exist_ok=True)

    # ---- install state ------------------------------------------------------------------------
    @property
    def state_file(self) -> Path:
        return self.base / "state.json"

    def load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save_state(self, state: dict[str, Any]) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)


# ---------------------------------------------------------------------------------- workspace sync
def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def _on_rm_error(func, path, _exc):  # noqa: ANN001
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _clear_except_preserved(folder: Path) -> None:
    for entry in list(os.scandir(folder)):
        path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False) and not _is_link(path):
            if entry.name in PRESERVED_DIRS:
                continue
            _clear_except_preserved(path)
            if not any(path.iterdir()):
                path.rmdir()
        else:
            try:
                path.unlink()
            except PermissionError:
                os.chmod(path, stat.S_IWRITE)
                path.unlink()


def sync_workspace(source: Path, work: Path) -> dict[str, int]:
    """Make ``work`` an exact copy of ``source``'s files (except skipped folders and links).

    Installed ``node_modules`` folders already in ``work`` are kept. Returns counts.
    """
    source, work = source.resolve(), work.resolve()
    if work == source or work.is_relative_to(source) or source.is_relative_to(work):
        raise UnsafePathError("the execution workspace must be separate from the project folder")
    work.mkdir(parents=True, exist_ok=True)
    _clear_except_preserved(work)
    files = size = skipped_links = 0
    for current, dirs, names in os.walk(source, followlinks=False):
        cur = Path(current)
        kept = []
        for d in dirs:
            full = cur / d
            if d in SKIP_DIRS or _is_link(full) or (full / "pyvenv.cfg").is_file():
                skipped_links += _is_link(full)
                continue
            kept.append(d)
        dirs[:] = kept
        target_dir = work / cur.relative_to(source)
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            src = cur / name
            if _is_link(src):
                skipped_links += 1
                continue
            try:
                length = src.stat().st_size
            except OSError:
                continue
            if length > MAX_FILE_BYTES:
                continue
            files += 1
            size += length
            if files > MAX_SYNC_FILES or size > MAX_SYNC_BYTES:
                raise SandboxError(f"The project is too large to execute (more than {MAX_SYNC_FILES} files or "
                                   f"{MAX_SYNC_BYTES // (1024 * 1024)} MB)")
            shutil.copyfile(src, target_dir / name)
    return {"files": files, "bytes": size, "skipped_links": skipped_links}


def remove_execution_dir(paths: ExecutionPaths, execution_root: Path) -> None:
    root = execution_root.resolve()
    if paths.base.exists() and paths.base.is_relative_to(root) and paths.base != root:
        shutil.rmtree(paths.base, onexc=_on_rm_error)


# ---------------------------------------------------------------------------------- tool lookup
def base_python(settings: Settings) -> str:
    if settings.execution_python:
        return settings.execution_python
    return getattr(sys, "_base_executable", None) or sys.executable


def host_node() -> tuple[str | None, str | None]:
    """(node executable, npm-cli.js) on this machine, if Node.js is installed."""
    node = shutil.which("node")
    if not node:
        return None, None
    node_dir = Path(node).resolve().parent
    candidates = [node_dir / "node_modules/npm/bin/npm-cli.js",          # Windows installer
                  node_dir.parent / "lib/node_modules/npm/bin/npm-cli.js"]  # nodejs.org tarballs, nvm
    npm = shutil.which("npm")
    if npm:  # Debian/Ubuntu packages: /usr/bin/npm -> /usr/share/nodejs/npm/bin/npm-cli.js
        real = Path(npm).resolve()
        candidates += [real, real.parent / "npm-cli.js"]
    for candidate in candidates:
        if candidate.name == "npm-cli.js" and candidate.is_file():
            return str(Path(node).resolve()), str(candidate)
    return str(Path(node).resolve()), None


def venv_python(venv: Path, *, windows: bool) -> Path:
    return venv / ("Scripts/python.exe" if windows else "bin/python")


def venv_has_package(venv: Path, package: str) -> bool:
    patterns = (f"Lib/site-packages/{package}", f"lib/python3*/site-packages/{package}")
    return any(any(venv.glob(p)) for p in patterns)


# ---------------------------------------------------------------------------------- environments
def host_env(paths: ExecutionPaths, *, cwd: Path, venv: Path | None, node: str | None,
             port: int | None, node_env: str = "development") -> dict[str, str]:
    """A minimal environment: nothing of the backend's own (no API keys, tokens or user profile)."""
    env = {k: os.environ[k] for k in SAFE_ENV_FROM_HOST if k in os.environ}
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    path = []
    if venv is not None:
        path.append(str(venv / ("Scripts" if os.name == "nt" else "bin")))
    path.append(str(cwd / "node_modules" / ".bin"))
    if node:
        path.append(str(Path(node).parent))
    if os.name == "nt":
        path += [rf"{system_root}\System32", system_root, rf"{system_root}\System32\Wbem"]
    else:
        path += ["/usr/local/bin", "/usr/bin", "/bin"]
    home = paths.host / "home"
    tmp = paths.host / "tmp"
    env.update({
        "PATH": os.pathsep.join(path), "HOME": str(home), "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp),
        "npm_config_cache": str(paths.host / "npm-cache"), "npm_config_update_notifier": "false",
        "npm_config_fund": "false", "npm_config_audit": "false",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", "PIP_PROGRESS_BAR": "off",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
        "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0", "NODE_ENV": node_env,
    })
    if venv is not None:
        env["VIRTUAL_ENV"] = str(venv)
    if port:
        env["PORT"] = str(port)
        env["HOST"] = "127.0.0.1"  # frameworks that read HOST stay on loopback, off the local network
    for folder in (home / "AppData" / "Roaming", home / "AppData" / "Local", tmp):
        folder.mkdir(parents=True, exist_ok=True)
    return env


def docker_env(*, venv: str | None, port: int | None, node_env: str = "development") -> dict[str, str]:
    path = ([f"{venv}/bin"] if venv else []) + ["node_modules/.bin", "/usr/local/sbin", "/usr/local/bin",
                                                 "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
    env = {
        "PATH": ":".join(path), "HOME": "/tmp", "npm_config_cache": "/cache/npm-cache",
        "npm_config_update_notifier": "false", "npm_config_fund": "false", "npm_config_audit": "false",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", "PIP_CACHE_DIR": "/cache/pip-cache",
        "PIP_PROGRESS_BAR": "off", "npm_config_progress": "false",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0",
        "NODE_ENV": node_env,
    }
    if venv:
        env["VIRTUAL_ENV"] = venv
    if port:
        env["PORT"] = str(port)
        env["HOST"] = "0.0.0.0"  # inside the container; published on 127.0.0.1 only
    return env
