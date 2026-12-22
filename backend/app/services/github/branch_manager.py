"""Branch selection for connected repositories.

Phase 3: choose which branch to clone from what the remote actually has.
Phase 4 adds local working branches and checkpoints here.
"""

from __future__ import annotations

from app.services.github.repo_url import validate_branch_name
from app.services.github.repository_manager import GitOperationError, RemoteInfo


def choose_branch(requested: str | None, remote: RemoteInfo, api_default: str | None) -> str:
    """The requested branch if it exists on the remote, otherwise the default branch."""
    if requested:
        name = validate_branch_name(requested)
        if remote.branches and name not in remote.branches:
            sample = ", ".join(remote.branches[:15]) + (" ..." if len(remote.branches) > 15 else "")
            raise GitOperationError(f"Branch '{name}' does not exist. Available branches: {sample}", "branch")
        return name
    default = remote.default_branch or api_default
    if default:
        return default
    if remote.branches:
        for candidate in ("main", "master"):
            if candidate in remote.branches:
                return candidate
        return remote.branches[0]
    raise GitOperationError("The repository is empty (it has no branches)", "branch")
