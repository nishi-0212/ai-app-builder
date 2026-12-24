from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Response

from app.api.deps import DatabaseDep, SettingsDep
from app.core.storage import storage_status
from app.utils.system_checks import collect_system_status_async

router = APIRouter(prefix="/api/health", tags=["health"])


@router.get("")
def health(db: DatabaseDep, settings: SettingsDep, response: Response) -> dict[str, Any]:
    """Fast liveness/readiness check: application, database and workspace folders."""
    started = time.perf_counter()
    try:
        db.ping()
        database = {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 2)}
    except Exception as exc:  # report, don't crash the health endpoint
        database = {"ok": False, "error": type(exc).__name__}
    workspaces = {
        name: path.is_dir()
        for name, path in {
            "generated_projects": settings.generated_projects_dir,
            "github_projects": settings.github_projects_dir,
            "execution": settings.execution_dir,
        }.items()
    }
    healthy = database["ok"] and all(workspaces.values())
    if not healthy:
        response.status_code = 503
    return {
        "status": "ok" if healthy else "degraded",
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "time": datetime.now(UTC).isoformat(),
        "database": database,
        "workspaces": workspaces,
        "storage": storage_status(settings).as_dict(),
    }


@router.get("/system")
async def system_health() -> dict[str, Any]:
    """Detect local tooling needed by later phases (Git, Docker, Node, Redis)."""
    return await collect_system_status_async()
