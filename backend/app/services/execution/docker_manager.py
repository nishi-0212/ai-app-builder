"""Docker isolation: availability, the hardened ``docker run`` command line, and clean-up.

Every container gets:

* only the project's execution copy (``/work``) and report folder (``/reports``) as bind mounts, and
  per-project named volumes for installed packages (``/cache``: venvs and pip/npm caches;
  ``node_modules``). Volumes live inside Docker's VM: installing into a Windows bind mount was ~10x
  slower. Never the Docker socket, never the real project folder, never the backend's data or credentials;
* ``--network none`` (no network at all) except for dependency installation, which needs a package
  registry, and for servers the user explicitly publishes on a port (published on 127.0.0.1 only);
* memory (swap included), CPU and process-count limits; all Linux capabilities dropped;
  ``no-new-privileges``; read-only root filesystem with a size-limited ``/tmp``; an unprivileged
  user (uid 1000); ``--init`` so signals and zombie processes are handled;
* a unique name, so a timeout or cancel can ``docker kill`` it (killing the CLI alone would leave
  the container running).
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

from app.core.config import Settings

logger = logging.getLogger(__name__)

CONTAINER_PREFIX = "aiab-exec-"
UNPRIVILEGED_USER = "1000:1000"


class DockerManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._cached: tuple[float, dict] | None = None
        # Volumes are named per installation, so two checkouts/databases never share packages.
        self.instance = hashlib.sha1(str(settings.execution_dir.resolve()).lower().encode(),
                                     usedforsecurity=False).hexdigest()[:8]

    def volume_name(self, project_id: int, purpose: str) -> str:
        return f"aiab-{self.instance}-p{project_id}-{purpose}"[:120]

    def ensure_volume(self, name: str, image: str) -> None:
        """Create the volume if needed and hand it to the unprivileged container user."""
        if self._cli("volume", "inspect", name, timeout=20).returncode == 0:
            return
        created = self._cli("volume", "create", "--label", "ai-app-builder=1", name, timeout=30)
        if created.returncode != 0:
            raise OSError(f"docker volume create failed: {created.stderr.strip()[:300]}")
        chown = self._cli("run", "--rm", "--network", "none", "--cap-drop", "ALL", "--cap-add", "CHOWN",
                          "--user", "0:0", "-v", f"{name}:/v", image, "chown", UNPRIVILEGED_USER, "/v", timeout=120)
        if chown.returncode != 0:
            raise OSError(f"preparing volume {name} failed: {chown.stderr.strip()[:300]}")

    def remove_project_volumes(self, project_id: int) -> int:
        if not self.available():
            return 0
        try:
            names = self._cli("volume", "ls", "-q", "--filter", f"name=aiab-{self.instance}-p{project_id}-",
                              timeout=20).stdout.split()
            names = [n for n in names if n.startswith(f"aiab-{self.instance}-p{project_id}-")]
            if names:
                self._cli("volume", "rm", "-f", *names, timeout=60)
            return len(names)
        except (subprocess.TimeoutExpired, OSError):
            return 0

    @property
    def executable(self) -> str | None:
        return shutil.which("docker")

    def _cli(self, *args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.executable or "docker", *args], capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def status(self, *, refresh: bool = False) -> dict:
        """``{"installed", "available", "server_version", "error"}``; cached for a short time."""
        with self._lock:
            now = time.monotonic()
            if not refresh and self._cached and now - self._cached[0] < self.settings.docker_status_cache_seconds:
                return self._cached[1]
            result = {"installed": self.executable is not None, "available": False, "server_version": None,
                      "error": None}
            if not result["installed"]:
                result["error"] = "Docker is not installed"
            else:
                try:
                    proc = self._cli("version", "--format", "{{.Server.Version}}",
                                     timeout=self.settings.docker_check_timeout_seconds)
                    version = proc.stdout.strip()
                    if proc.returncode == 0 and version:
                        result.update(available=True, server_version=version)
                    else:
                        result["error"] = "The Docker daemon is not running (start Docker Desktop)"
                except (subprocess.TimeoutExpired, OSError) as exc:
                    result["error"] = f"Docker did not answer: {type(exc).__name__}"
            self._cached = (now, result)
            return result

    def available(self) -> bool:
        return bool(self.status()["available"])

    def image_present(self, image: str) -> bool:
        try:
            return self._cli("image", "inspect", "--format", "{{.Id}}", image, timeout=20).returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def kill(self, name: str) -> None:
        try:
            self._cli("kill", name, timeout=20)
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("docker kill %s did not complete", name)

    def remove_leftovers(self) -> int:
        """Containers of this app left by a crashed backend (``--rm`` removes the normal ones)."""
        if not self.available():
            return 0
        try:
            proc = self._cli("ps", "-aq", "--filter", f"name={CONTAINER_PREFIX}", timeout=20)
            ids = proc.stdout.split()
            if ids:
                self._cli("rm", "-f", *ids, timeout=60)
            return len(ids)
        except (subprocess.TimeoutExpired, OSError):
            return 0

    def run_argv(self, *, name: str, image: str, work: Path, cache: str | Path, reports: Path, workdir: str,
                 argv: list[str], env: dict[str, str], network: bool, port: int | None,
                 volumes: list[tuple[str, str]] = ()) -> list[str]:
        """``cache``: a named volume (or a folder); ``volumes``: extra (named volume, container path) mounts."""
        s = self.settings
        memory = f"{s.execution_memory_mb}m"
        cmd = [
            self.executable or "docker", "run", "--rm", "--init", "--name", name,
            "--network", "bridge" if (network or port) else "none",
            "--memory", memory, "--memory-swap", memory, "--cpus", str(s.execution_cpus),
            "--pids-limit", str(s.execution_pids_limit),
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,exec,size=512m",
            "--user", UNPRIVILEGED_USER,
            "-v", f"{work}:/work", "-v", f"{cache}:/cache", "-v", f"{reports}:/reports",
            "-w", workdir,
        ]
        for volume, target in volumes:
            cmd += ["-v", f"{volume}:{target}"]
        if port:
            cmd += ["-p", f"127.0.0.1:{port}:{port}"]
        for key, value in env.items():
            cmd += ["-e", f"{key}={value}"]
        return [*cmd, image, *argv]
