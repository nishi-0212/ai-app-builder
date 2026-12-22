from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, SessionDep, SettingsDep, rate_limit
from app.core.exceptions import AuthenticationError, BadRequestError, ConflictError, NotFoundError, PermissionDeniedError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.modification import Modification
from app.models.project import Project
from app.models.user import User
from app.schemas.users import (
    LimitStatus,
    PasswordChange,
    TokenOut,
    UsageOut,
    UserCredentials,
    UserOut,
    UserRegister,
)
from app.services.llm.usage_tracker import UsageTracker, start_of_utc_day

router = APIRouter(prefix="/api/users", tags=["users"])

# A real hash so failed logins for unknown emails take the same time as wrong passwords.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def _check_password_strength(password: str, min_length: int) -> None:
    if len(password) < min_length:
        raise BadRequestError(f"Password must be at least {min_length} characters")
    if password.isdigit() or password.isalpha():
        raise BadRequestError("Password must mix letters with digits or symbols")


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("auth", "auth_rate_limit_per_minute"))],
)
def register(body: UserRegister, session: SessionDep, settings: SettingsDep) -> User:
    _check_password_strength(body.password, settings.min_password_length)
    if session.scalar(select(User.id).where(User.email == body.email)) is not None:
        raise ConflictError("An account with this email already exists")
    user = User(email=body.email, password_hash=hash_password(body.password))
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("An account with this email already exists") from exc
    return user


@router.post("/login", response_model=TokenOut, dependencies=[Depends(rate_limit("auth", "auth_rate_limit_per_minute"))])
def login(body: UserCredentials, request: Request, session: SessionDep, settings: SettingsDep) -> TokenOut:
    user = session.scalar(select(User).where(User.email == body.email))
    valid = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if user is None or not valid:
        raise AuthenticationError("Invalid email or password")
    if not user.is_active:
        raise PermissionDeniedError("Account is disabled")
    token, expires_in = create_access_token(user.id, request.app.state.jwt_secret, settings)
    return TokenOut(access_token=token, expires_in=expires_in, user=UserOut.model_validate(user))


@router.post("/demo-session", response_model=TokenOut,
             dependencies=[Depends(rate_limit("auth", "auth_rate_limit_per_minute"))])
def demo_session(request: Request, session: SessionDep, settings: SettingsDep) -> TokenOut:
    """Local demo mode: a session for the built-in demo user, without a sign-in screen.

    Only when DEMO_AUTO_LOGIN=true, never in production, and only for clients on this computer.
    The demo user has a random password nobody knows, so it can't be signed into any other way."""
    if not settings.demo_auto_login or settings.environment == "production":
        raise NotFoundError("Demo mode is not enabled")
    client = request.client.host if request.client else ""
    if client not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise PermissionDeniedError("Demo mode is only available on this computer")
    user = session.scalar(select(User).where(User.email == settings.demo_user_email))
    if user is None:
        user = User(email=settings.demo_user_email, password_hash=hash_password(secrets.token_urlsafe(32)))
        session.add(user)
        session.commit()
    if not user.is_active:
        raise PermissionDeniedError("Account is disabled")
    token, expires_in = create_access_token(user.id, request.app.state.jwt_secret, settings)
    return TokenOut(access_token=token, expires_in=expires_in, user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT,
             dependencies=[Depends(rate_limit("auth", "auth_rate_limit_per_minute"))])
def change_password(body: PasswordChange, user: CurrentUser, session: SessionDep, settings: SettingsDep) -> None:
    if not verify_password(body.current_password, user.password_hash):
        raise AuthenticationError("The current password is not correct")
    _check_password_strength(body.new_password, settings.min_password_length)
    if body.new_password == body.current_password:
        raise BadRequestError("The new password must be different from the current one")
    user.password_hash = hash_password(body.new_password)


@router.get("/usage", response_model=UsageOut)
def usage(user: CurrentUser, session: SessionDep, settings: SettingsDep, request: Request) -> UsageOut:
    tracker: UsageTracker = request.app.state.usage
    summary = tracker.user_summary(user.id)
    today = start_of_utc_day()
    projects = session.scalar(select(func.count(Project.id)).where(Project.user_id == user.id)) or 0
    generations_today = request.app.state.generation.generations_today(session, user.id)
    modifications_today = session.scalar(
        select(func.count(Modification.id)).where(Modification.user_id == user.id, Modification.created_at >= today)
    ) or 0

    def limit(max_value: int, used: int) -> LimitStatus:
        return LimitStatus(limit=max_value, used=used, remaining=max(0, max_value - used))

    return UsageOut(
        **summary,
        limits={
            "projects": limit(settings.max_projects_per_user, projects),
            "generations_today": limit(settings.max_generations_per_day, generations_today),
            "modifications_today": limit(settings.max_modifications_per_day, modifications_today),
        },
    )
