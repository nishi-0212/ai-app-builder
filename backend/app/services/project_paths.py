"""Projects keep working after the app's folder is moved or renamed.

Each project stores its absolute folder. When that folder no longer exists but the same project folder is found under
this installation's own workspaces (``<workspaces>/generated_projects/...`` or ``<workspaces>/github_projects/...``),
the stored location is updated. Nothing is moved, copied or deleted, and a project outside those folders is left alone.
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath, PureWindowsPath

from sqlalchemy import select

from app.core.config import Settings
from app.database.connection import Database
from app.models.project import Project

logger = logging.getLogger(__name__)
AREAS = ("generated_projects", "github_projects")


def _relocated(stored: str, settings: Settings) -> Path | None:
    parts = (PureWindowsPath(stored) if "\\" in stored else PurePosixPath(stored)).parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] in AREAS:
            rest = parts[i + 1:]
            if not rest:
                return None
            candidate = (settings.workspaces_dir / parts[i]).joinpath(*rest)
            return candidate if candidate.is_dir() else None
    return None


def repair_moved_projects(db: Database, settings: Settings) -> int:
    fixed = 0
    with db.session() as session:
        for project in session.scalars(select(Project)):
            if not project.path or Path(project.path).is_dir():
                continue
            new = _relocated(project.path, settings)
            if new is not None:
                project.path = str(new.resolve())
                fixed += 1
    if fixed:
        logger.info("Found %d project folder(s) at their new location after the app folder moved", fixed)
    return fixed
