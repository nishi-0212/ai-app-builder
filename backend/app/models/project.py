from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.models._common import TimestampMixin, enum_check

if TYPE_CHECKING:
    from app.models.conversation import Conversation
    from app.models.execution import Execution
    from app.models.generation import Generation
    from app.models.jobs import Job
    from app.models.modification import Modification
    from app.models.repository import Repository
    from app.models.user import User

PROJECT_TYPES = ("generated", "github")
PROJECT_STATUSES = (
    "pending",
    "generating",
    "needs_input",  # waiting for the user to answer clarification questions
    "ready",
    "validation_failed",  # files exist but static validation still reports errors
    "failed",
    "cancelled",
    "cloning",
    "analyzing",
)


class Project(TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_projects_user_id_name"),
        CheckConstraint(enum_check("project_type", PROJECT_TYPES), name="project_type_valid"),
        CheckConstraint(enum_check("status", PROJECT_STATUSES), name="status_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    project_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending", nullable=False)
    path: Mapped[str] = mapped_column(String(1024), unique=True, nullable=False)
    repository_url: Mapped[str | None] = mapped_column(String(1024))
    branch: Mapped[str | None] = mapped_column(String(255))
    # Sensitive projects are only ever sent to local AI providers.
    local_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)

    owner: Mapped[User] = relationship(back_populates="projects")
    conversations: Mapped[list[Conversation]] = relationship(back_populates="project", cascade="all, delete-orphan")
    modifications: Mapped[list[Modification]] = relationship(back_populates="project", cascade="all, delete-orphan")
    executions: Mapped[list[Execution]] = relationship(back_populates="project", cascade="all, delete-orphan")
    jobs: Mapped[list[Job]] = relationship(back_populates="project", cascade="all, delete-orphan")
    repository: Mapped[Repository | None] = relationship(
        back_populates="project", cascade="all, delete-orphan", uselist=False
    )
    generations: Mapped[list[Generation]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="Generation.id"
    )
