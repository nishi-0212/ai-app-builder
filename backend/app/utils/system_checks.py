"""Detects local tooling (Git, Docker, Node, Redis) without assuming anything is installed."""

from __future__ import annotations

import asyncio
import platform
import shutil
import socket
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse


def _run(args: list[str], timeout: float) -> tuple[bool, str]:
    exe = shutil.which(args[0])
    if exe is None:
        return False, "not installed (not found on PATH)"
    try:
        proc = subprocess.run(
            [exe, *args[1:]],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout:.0f}s"
    except OSError as exc:
        return False, f"failed to run: {exc}"
    stdout, stderr = (proc.stdout or "").strip(), (proc.stderr or "").strip()
    output = (stdout if proc.returncode == 0 or not stderr else stderr).splitlines()
    first = output[0] if output else ""
    return proc.returncode == 0, first[:300]


def _tcp_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _check_tool(args: list[str], timeout: float = 10.0) -> dict[str, Any]:
    ok, detail = _run(args, timeout)
    return {"available": ok, "detail": detail}


def collect_system_status(redis_url: str = "redis://localhost:6379") -> dict[str, Any]:
    docker_cli = _check_tool(["docker", "--version"])
    docker_daemon = (
        _check_tool(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=15.0)
        if docker_cli["available"]
        else {"available": False, "detail": "docker CLI not installed"}
    )
    parsed = urlparse(redis_url)
    redis_up = _tcp_open(parsed.hostname or "localhost", parsed.port or 6379)
    return {
        "platform": platform.platform(),
        "python": {"available": True, "detail": sys.version.split()[0]},
        "git": _check_tool(["git", "--version"]),
        "node": _check_tool(["node", "--version"]),
        "npm": _check_tool(["npm", "--version"]),
        "docker_cli": docker_cli,
        "docker_daemon": docker_daemon,
        "redis": {
            "available": redis_up,
            "detail": f"reachable at {parsed.hostname}:{parsed.port or 6379}" if redis_up else "not reachable",
        },
    }


async def collect_system_status_async() -> dict[str, Any]:
    return await asyncio.to_thread(collect_system_status)
