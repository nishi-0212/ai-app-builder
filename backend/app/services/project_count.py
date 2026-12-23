"""How many projects count toward a user's project limit.

A GitHub import that failed (or was cancelled) before anything was copied holds no code: it
does not count, so a mistyped link never uses up one of the user's project slots.
"""

from __future__ import annotations

from sqlalchemy import and_, func, not_, select

from app.models.project import Project
from app.models.repository import Repository

FAILED_STATUSES = ("failed", "cancelled")


def never_imported():
    """SQL condition: a GitHub project whose import failed before the clone finished."""
    return and_(Project.project_type == "github", Project.status.in_(FAILED_STATUSES),
                Project.id.in_(select(Repository.project_id).where(Repository.cloned_at.is_(None))))


def counted_projects(session, user_id: int, *, exclude_id: int | None = None) -> int:
    query = select(func.count(Project.id)).where(Project.user_id == user_id, not_(never_imported()))
    if exclude_id is not None:
        query = query.where(Project.id != exclude_id)
    return session.scalar(query) or 0
