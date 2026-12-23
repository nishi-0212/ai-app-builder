from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: int | None
    job_type: str
    status: str
    progress: int
    message: str | None
    error: str | None
    result: dict[str, Any] | None
    cancel_requested: bool
    attempts: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    queue_position: int | None = None  # while queued: 1 = next to start


class JobEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    message: str
    progress: int | None
    created_at: datetime
