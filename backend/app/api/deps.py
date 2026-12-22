"""Shared FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AuthenticationError, NotFoundError, PermissionDeniedError
from app.core.security import decode_access_token
from app.database.connection import Database
from app.models.project import Project
from app.models.user import User
from app.services.generation.generation_service import GenerationService
from app.services.llm.provider_manager import ProviderManager

_bearer = HTTPBearer(auto_error=False, description="Paste the access_token from POST /api/users/login")


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_database(request: Request) -> Database:
    return request.app.state.db


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.db.session() as session:
        yield session


# scope="function": commit BEFORE the response is sent. FastAPI's default ("request") runs the
# code after `yield` once the response is already on its way, so a client could be told
# "deleted"/"created" before the commit happened (or even if it failed), and its next request
# could still see the old data.
_SESSION = Depends(get_session, scope="function")


def get_ai(request: Request) -> ProviderManager:
    return request.app.state.ai


def get_current_user(
    request: Request,
    session: Annotated[Session, _SESSION],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError()
    user_id = decode_access_token(credentials.credentials, request.app.state.jwt_secret, request.app.state.settings)
    user = session.get(User, user_id)
    if user is None:
        raise AuthenticationError("User no longer exists")
    if not user.is_active:
        raise PermissionDeniedError("Account is disabled")
    return user


def rate_limit(bucket: str, limit_setting: str) -> Callable[[Request], None]:
    """Per-client-IP limiter, configured by a Settings attribute name."""

    def dependency(request: Request) -> None:
        settings: Settings = request.app.state.settings
        client = request.client.host if request.client else "unknown"
        request.app.state.rate_limiter.hit(f"{bucket}:{client}", int(getattr(settings, limit_setting)))

    return dependency


SessionDep = Annotated[Session, _SESSION]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AIDep = Annotated[ProviderManager, Depends(get_ai)]
DatabaseDep = Annotated[Database, Depends(get_database)]


def get_owned_project(session: Session, user: User, project_id: int) -> Project:
    """Projects of other users are reported as not found (no existence leak)."""
    project = session.get(Project, project_id)
    if project is None or project.user_id != user.id:
        raise NotFoundError("Project not found")
    return project


def get_generation_service(request: Request) -> GenerationService:
    return request.app.state.generation


GenerationDep = Annotated[GenerationService, Depends(get_generation_service)]
