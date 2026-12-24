from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import TimestampMixin, UTCDateTime, enum_check, utcnow

if TYPE_CHECKING:
    from app.models.project import Project

USER_STATUSES = ("active", "disabled")


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint(enum_check("status", USER_STATUSES), name="status_valid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active", nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The GitHub account connected with "Connect GitHub" (its access token, encrypted like saved tokens).
    github_login: Mapped[str | None] = mapped_column(String(100), nullable=True)
    github_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_connected_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    projects: Mapped[list[Project]] = relationship(back_populates="owner", cascade="all, delete-orphan")
    ai_preference: Mapped[UserAIPreference | None] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None


class UserAIPreference(Base):
    """A user's chosen provider/model and their external-provider consent."""

    __tablename__ = "user_ai_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(255))
    # When False, this user's AI work is restricted to local providers (Ollama).
    allow_external_providers: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="ai_preference")
