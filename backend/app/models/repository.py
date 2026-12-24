from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import TimestampMixin, UTCDateTime, enum_check

if TYPE_CHECKING:
    from app.models.project import Project

REPO_PROTOCOLS = ("https", "ssh")
FILE_CATEGORIES = ("source", "test", "config", "dependency", "docs", "asset", "binary", "other")
PARSE_STATUSES = ("parsed", "syntax_error", "skipped", "unsupported")


class Repository(TimestampMixin, Base):
    """A GitHub repository cloned into a project's folder, and what is known about it."""

    __tablename__ = "repositories"
    __table_args__ = (CheckConstraint(enum_check("protocol", REPO_PROTOCOLS), name="protocol_valid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    host: Mapped[str] = mapped_column(String(64), default="github.com", nullable=False)
    owner: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)  # canonical https URL, never with credentials
    clone_url: Mapped[str] = mapped_column(String(512), nullable=False)  # https or ssh form actually used
    protocol: Mapped[str] = mapped_column(String(8), nullable=False)
    requested_branch: Mapped[str | None] = mapped_column(String(255))
    default_branch: Mapped[str | None] = mapped_column(String(255))
    branch: Mapped[str | None] = mapped_column(String(255))  # branch checked out locally
    branches: Mapped[list[str] | None] = mapped_column(JSON)
    is_private: Mapped[bool | None] = mapped_column(Boolean)
    description: Mapped[str | None] = mapped_column(Text)
    remote_size_kb: Mapped[int | None] = mapped_column(Integer)
    head_commit: Mapped[str | None] = mapped_column(String(64))
    disk_bytes: Mapped[int | None] = mapped_column(BigInteger)
    file_count: Mapped[int | None] = mapped_column(Integer)
    cloned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Fernet ciphertext; None unless the user explicitly chose to save the token.
    encrypted_token: Mapped[str | None] = mapped_column(Text)
    # Consent to send this repository's contents to external (cloud) AI providers.
    external_ai_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # Changes sent back to GitHub on the user's click, newest last: [{number, url, branch, commit, title, sent_at}]
    pull_requests: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    ai_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    ai_summary_error: Mapped[str | None] = mapped_column(Text)
    analyzed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)

    project: Mapped[Project] = relationship(back_populates="repository")


class CodeFile(Base):
    """Per-file index entry: classification, size, and extracted symbols/imports."""

    __tablename__ = "code_files"
    __table_args__ = (
        UniqueConstraint("project_id", "path", name="uq_code_files_project_id_path"),
        CheckConstraint(enum_check("category", FILE_CATEGORIES), name="category_valid"),
        CheckConstraint(enum_check("parse_status", PARSE_STATUSES), name="parse_status_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    lines: Mapped[int | None] = mapped_column(Integer)
    sha1: Mapped[str | None] = mapped_column(String(40))
    parse_status: Mapped[str] = mapped_column(String(16), nullable=False)
    symbols: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    imports: Mapped[list[str] | None] = mapped_column(JSON)
    # Routes, models, entry-point hints found in this file.
    facts: Mapped[dict[str, Any] | None] = mapped_column(JSON)
