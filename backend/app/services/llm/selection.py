"""Per-user model selection and consent, turned into an ``AIContext``."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserAIPreference
from app.services.llm.provider_manager import AIContext


def get_preference(session: Session, user_id: int) -> UserAIPreference | None:
    return session.scalar(select(UserAIPreference).where(UserAIPreference.user_id == user_id))


def save_preference(
    session: Session,
    user_id: int,
    *,
    provider: str | None,
    model: str | None,
    allow_external_providers: bool | None,
) -> UserAIPreference:
    pref = get_preference(session, user_id)
    if pref is None:
        pref = UserAIPreference(user_id=user_id)
        session.add(pref)
    pref.provider = provider
    pref.model = model
    if allow_external_providers is not None:
        pref.allow_external_providers = allow_external_providers
    session.flush()
    return pref


def context_for_user(
    session: Session,
    user: User,
    *,
    purpose: str,
    provider: str | None = None,
    model: str | None = None,
    local_only: bool = False,
    project_id: int | None = None,
    project_local_only: bool = False,
) -> AIContext:
    """Explicit provider/model override the saved preference. Local-only applies
    if requested, if the project is marked sensitive, or if the user withdrew
    consent for external providers."""
    pref = get_preference(session, user.id)
    if provider is None and pref is not None and pref.provider:
        provider = pref.provider
        if model is None:
            model = pref.model
    restrict = local_only or project_local_only or (pref is not None and not pref.allow_external_providers)
    return AIContext(
        user_id=user.id,
        project_id=project_id,
        purpose=purpose,
        provider=provider,
        model=model,
        local_only=restrict,
    )
