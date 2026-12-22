"""Local git operations for the modification workflow: checkpoints, commits, rollback, history.

All commands go through ``RepositoryManager.run_git`` (sanitised environment, hardened
config), plus: hooks disabled (``core.hooksPath`` points at an empty folder, so repository
or global hooks never run), no commit signing, a fixed author. Commits include ONLY the
files of the modification (``git commit --only -- <paths>``), so anything else the user has
staged or changed is left alone. Nothing is ever pushed.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

import git

from app.core.config import Settings
from app.services.github.repository_manager import GitOperationError, RepositoryManager

HEX = re.compile(r"^[0-9a-f]{7,64}$")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Head:
    commit: str | None
    branch: str | None


class GitWorkspace:
    def __init__(self, settings: Settings, manager: RepositoryManager):
        self.settings = settings
        self.git = manager
        self.empty_hooks = settings.data_dir / "no-git-hooks"
        self.empty_hooks.mkdir(parents=True, exist_ok=True)

    def run(self, root: Path, *args: str, timeout: float | None = None) -> str:
        options = [
            "-c", f"core.hooksPath={self.empty_hooks.resolve().as_posix()}",
            "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
            "-c", f"user.name={self.settings.git_author_name}", "-c", f"user.email={self.settings.git_author_email}",
            "-c", "core.quotepath=false",
        ]
        out, _err = self.git.run_git([*options, *args], cwd=root,
                                     timeout=timeout or self.settings.git_commit_timeout_seconds)
        return out

    # ---- state --------------------------------------------------------------------------------
    @staticmethod
    def is_repository(root: Path) -> bool:
        return (root / ".git").is_dir()

    def ensure_repository(self, root: Path) -> bool:
        """Make ``root`` a git repository with an initial commit if it is not one. True if created."""
        if self.is_repository(root):
            if self.head(root).commit is None:
                self._initial_commit(root)
            return False
        self.run(root, "init", "-q")
        self._initial_commit(root)
        return True

    def _initial_commit(self, root: Path) -> None:
        self._run_retrying_writes(root, "add", "-A")
        self._run_retrying_writes(root, "commit", "-q", "--allow-empty", "-m", "Initial state (before AI modifications)")

    @staticmethod
    def head(root: Path) -> Head:
        with git.Repo(root) as repo:
            try:
                commit = repo.head.commit.hexsha
            except ValueError:  # no commits yet
                commit = None
            branch = None if repo.head.is_detached else repo.active_branch.name
            return Head(commit, branch)

    def changed_paths(self, root: Path, paths: list[str]) -> list[str]:
        """Which of ``paths`` differ from HEAD (modified, staged, deleted or untracked)."""
        if not paths:
            return []
        out = self.run(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths)
        changed = []
        entries = out.split("\0")
        i = 0
        while i < len(entries):
            entry = entries[i]
            if len(entry) > 3:
                changed.append(entry[3:])
                if entry[0] in "RC":  # renames carry the source path as the next entry
                    i += 1
            i += 1
        return changed

    # ---- changes ---------------------------------------------------------------------------------
    def tag_checkpoint(self, root: Path, name: str, commit: str) -> str | None:
        try:
            self.run(root, "tag", "-f", name, commit)
            return name
        except GitOperationError:
            return None

    # On Windows an antivirus or indexer briefly locking a freshly written object file makes git
    # fail with "unable to write ... Permission denied" (seen live). Nothing was committed then, so
    # the same command is retried a bounded number of times after a short pause.
    TRANSIENT_WRITE_ERRORS = ("permission denied", "unable to write", "unable to create", "file exists")
    WRITE_RETRY_DELAYS = (0.5, 1.5, 3.0)

    def _run_retrying_writes(self, root: Path, *args: str) -> str:
        for delay in (*self.WRITE_RETRY_DELAYS, None):
            try:
                return self.run(root, *args)
            except GitOperationError as exc:
                if delay is None or not any(m in str(exc).lower() for m in self.TRANSIENT_WRITE_ERRORS):
                    raise
                time.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def commit_paths(self, root: Path, paths: list[str], message: str) -> str:
        self._run_retrying_writes(root, "add", "-A", "--", *paths)
        self._run_retrying_writes(root, "commit", "-q", "--only", "-m", message, "--", *paths)
        commit = self.head(root).commit
        assert commit
        return commit

    def unstage(self, root: Path, paths: list[str]) -> None:
        try:
            self.run(root, "reset", "-q", "--", *paths)
        except GitOperationError:
            pass

    # ---- history ---------------------------------------------------------------------------------
    def log(self, root: Path, limit: int) -> list[dict]:
        out = self.run(root, "log", f"-n{limit}", "--no-color", "--format=%x1e%H%x1f%an%x1f%aI%x1f%s", "--numstat")
        commits = []
        for record in out.split("\x1e"):
            if not record.strip():
                continue
            header, _, rest = record.partition("\n")
            commit, author, date, subject = (header.split("\x1f") + ["", "", "", ""])[:4]
            files = []
            for line in rest.splitlines():
                parts = line.split("\t")
                if len(parts) == 3:
                    files.append({"path": parts[2], "additions": int(parts[0]) if parts[0].isdigit() else None,
                                  "deletions": int(parts[1]) if parts[1].isdigit() else None})
            commits.append({"commit": commit, "author": author, "committed_at": date, "summary": subject[:200],
                            "files": files})
        return commits

    def show(self, root: Path, commit: str, max_chars: int = 400_000) -> str:
        if not HEX.match(commit):
            raise GitOperationError("Not a commit id", "other")
        out = self.run(root, "show", "--no-color", "--format=commit %H%nAuthor: %an%nDate: %aI%n%n    %s%n",
                       "--patch", "--stat", commit)
        return out[:max_chars] + ("\n... (diff truncated)\n" if len(out) > max_chars else "")
