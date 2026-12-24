"""Where the app keeps its data, and whether that place survives a restart.

On a hosting service such as Render, a container's own disk is temporary: it is replaced on every restart and
deploy, and everything in it (database, projects, saved settings) is lost. Only a separately attached disk (a
"persistent disk", mounted at a folder such as /data) keeps it. This module tells the two apart so that the app
can say so at start-up instead of losing data silently.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

from app.core.config import Settings


@dataclass(frozen=True)
class StorageStatus:
    data_dir: str
    workspaces_dir: str
    database: str  # "sqlite file in <path>" or "external database"
    persistent: bool
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)


def _on_windows() -> bool:
    return os.name == "nt"


def _in_container() -> bool:
    return Path("/.dockerenv").exists() or bool(os.environ.get("RENDER")) or bool(os.environ.get("KUBERNETES_SERVICE_HOST"))


def _mount_point(path: Path) -> Path:
    """The folder the disk holding ``path`` is mounted at ('/' when it is the container's own disk)."""
    current = path.resolve()
    while not os.path.ismount(current) and current != current.parent:
        current = current.parent
    return current


def storage_status(settings: Settings) -> StorageStatus:
    data = settings.data_dir.resolve()
    work = settings.workspaces_dir.resolve()
    external_db = not settings.resolved_database_url.startswith("sqlite")
    database = "external database" if external_db else f"sqlite file in {data}"
    if settings.storage_persistent is not None:  # set by whoever deploys it, who knows best
        return StorageStatus(str(data), str(work), database, settings.storage_persistent,
                             "STORAGE_PERSISTENT is set")
    if _on_windows() or not _in_container():
        return StorageStatus(str(data), str(work), database, True, "a folder on this computer's own disk")
    temporary = [str(p) for p in {data, work} if _mount_point(p) == Path("/")]
    if temporary:
        return StorageStatus(str(data), str(work), database, False,
                             f"{', '.join(sorted(temporary))} is on the container's temporary disk: it is wiped "
                             "on every restart and deploy. Attach a persistent disk at that folder.")
    return StorageStatus(str(data), str(work), database, True, "on an attached disk")
