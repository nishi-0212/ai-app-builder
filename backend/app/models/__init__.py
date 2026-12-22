"""Import every model so ``Base.metadata`` is complete (used by Alembic)."""

from app.models.conversation import Conversation
from app.models.execution import Execution
from app.models.generation import Generation
from app.models.jobs import Job, JobEvent
from app.models.modification import Modification
from app.models.project import Project
from app.models.repository import CodeFile, Repository
from app.models.usage import UsageRecord
from app.models.user import User, UserAIPreference

__all__ = [
    "Conversation",
    "Execution",
    "Generation",
    "Job",
    "JobEvent",
    "Modification",
    "Project",
    "CodeFile",
    "Repository",
    "UsageRecord",
    "User",
    "UserAIPreference",
]
