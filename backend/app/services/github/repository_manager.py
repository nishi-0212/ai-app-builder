"""Git operations on GitHub repositories.

Network operations (ls-remote, clone) run the Git CLI directly in a worker
thread so they can be cancelled, time-limited and size-limited; the process
tree is killed when any limit trips. Local inspection uses GitPython.

Hardening applied to every network command (repository content is untrusted):

* no interactive prompts, no stored credentials (Windows Credential Manager and
  editor-provided askpass helpers are disabled), so private access only ever
  uses the token the user supplied for this request;
* the token travels as an HTTP header via ``GIT_CONFIG_*`` environment
  variables: never on the command line, never written to ``.git/config``;
* SSH only trusts GitHub's published host keys (pinned below), BatchMode;
* no file:// or ext:: transports, no submodules, no symlinks, no LFS downloads;
* after cloning, pushing is disabled (``remote.origin.pushurl``) so nothing can
  reach GitHub without a later, explicit approval feature.
"""

from __future__ import annotations

import base64
import os
import re
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import git

from app.core.logging import redact

# Published at https://api.github.com/meta (ssh_keys); verified 2026-12-21.
GITHUB_KNOWN_HOSTS = """\
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
github.com ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg=
github.com ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCj7ndNxQowgcQnjshcLrqPEiiphnt+VTTvDP6mHBL9j1aNUkY4Ue1gvwnGLVlOhGeYrnZaMgRK6+PKCUXaDbC7qtbW8gIkhL7aGCsOr/C56SJMy/BCZfxd1nWzAOxSDPgVsmerOBYfNqltV9/hWCqBywINIR+5dIg6JTJ72pcEpEjcYgXkE2YEFXV1JHnsKgbLWNlhScqb2UmyRkQyytRLtL+38TGxkxCflmO+5Z8CSSNY7GidjMIZ7Q4zMjA2n1nGrlTDkzwDCsw+wqFPGQA179cnfGWOWRVruj16z6XyvxvjJwbz0wQZ75XK5tKSb7FNyeIEs4TT4jk+S4dhPeAUC5y+bDYirYgM4GC7uEnztnZyaVWQ7B381AK4Qdrwt51ZqExKbQpTUNn+EjqoTwvqNj4kqx5QUCI0ThS/YkOxJCXmPUWZbhjpCg56i+2aB6CmK2JGhn57K5mj0MNdBXA4/WnwH6XoPWJzK5Nyu2zB3nAZp+S5hpQs+p1vN1/wsjk=
"""
PUSH_DISABLED_URL = "no-push://pushing-is-disabled-by-ai-app-builder"
_INHERITED_TO_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH",
                      "GIT_SSH_COMMAND", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_PROXY_COMMAND",
                      "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR", "GIT_TRACE", "GIT_CURL_VERBOSE")


class GitOperationError(Exception):
    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.message = message
        self.kind = kind  # auth | not_found | ssh_key | host_key | network | timeout | too_large | cancelled | branch | other


@dataclass
class RemoteInfo:
    default_branch: str | None
    branches: list[str] = field(default_factory=list)
    heads: dict[str, str] = field(default_factory=dict)  # branch -> commit sha


@dataclass
class HeadInfo:
    commit: str
    summary: str
    author: str
    committed_at: datetime
    branch: str | None


def _classify(stderr: str, protocol: str) -> GitOperationError:
    text = stderr.lower()
    clean = redact(stderr.strip())[-800:]
    if "repository not found" in text or "not found" in text and "remote" in text:
        return GitOperationError("Repository not found, or the credentials have no access to it", "not_found")
    if "host key verification failed" in text:
        return GitOperationError("GitHub's SSH host key could not be verified", "host_key")
    if "permission denied (publickey" in text:
        return GitOperationError(
            "SSH authentication failed: no SSH key on this machine is authorised for this repository "
            "(add your key to GitHub or use the https URL with a token)", "ssh_key")
    if any(s in text for s in ("authentication failed", "could not read username", "terminal prompts disabled",
                               "invalid username or token", "403")):
        return GitOperationError(
            "Access denied. Private repositories need a personal access token with read access to the contents",
            "auth")
    if any(s in text for s in ("could not resolve host", "failed to connect", "timed out", "connection reset",
                               "unable to access", "network is unreachable")):
        return GitOperationError(f"Could not reach GitHub: {clean}", "network")
    if protocol == "ssh" and "connection closed" in text:
        return GitOperationError(f"SSH connection to GitHub failed: {clean}", "network")
    return GitOperationError(f"git failed: {clean}", "other")


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        proc.kill()
    try:
        proc.communicate(timeout=10)
    except Exception:  # noqa: BLE001
        pass


def directory_size(path: Path) -> int:
    """Total file size under ``path``, without opening any file.

    Uses scandir entries (on Windows the size comes from the directory listing). ``os.lstat``
    opens each file briefly, which can make git's rename of a fresh pack file fail with
    "Permission denied" while a clone is being watched.
    """
    total = 0
    stack = [os.fspath(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


class RepositoryManager:
    def __init__(self, data_dir: Path, *, allow_file_protocol: bool = False):
        self.known_hosts = Path(data_dir) / "github_known_hosts"
        self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        self.known_hosts.write_text(GITHUB_KNOWN_HOSTS, encoding="ascii")
        # Only tests use these, to clone local fixture repositories in place of github.com
        # (e.g. {"url.file:///C:/fixture.insteadOf": "https://github.com/acme/shop.git"}).
        self.allow_file_protocol = allow_file_protocol
        self.extra_config: dict[str, str] = {}

    # ---- process plumbing ------------------------------------------------------------------
    def _known_hosts_option(self) -> str:
        """``UserKnownHostsFile=...`` quoted for both layers that parse it.

        Git runs GIT_SSH_COMMAND through a shell (first layer), and ssh splits the option's
        value on whitespace because it accepts a list of files (second layer). Without both
        quotes, a data folder such as "New folder (2)" makes ssh read a non-existent file and
        every SSH connection fails host-key verification.
        """
        path = self.known_hosts.resolve().as_posix()
        if '"' in path or "'" in path:
            raise GitOperationError("The data folder path contains quote characters, which SSH cannot use")
        return shlex.quote(f'UserKnownHostsFile="{path}"')

    def _hardening(self) -> list[str]:
        options = {
            "protocol.file.allow": "always" if self.allow_file_protocol else "never",
            "protocol.ext.allow": "never",
            "core.symlinks": "false",
            "core.longpaths": "true",
            "core.autocrlf": "false",
            "core.fsmonitor": "false",
            "credential.helper": "",
            "submodule.recurse": "false",
            "advice.detachedHead": "false",
        }
        options.update(self.extra_config)
        args: list[str] = []
        for key, value in options.items():
            args += ["-c", f"{key}={value}"]
        return args

    def _env(self, token: str | None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k.upper() not in _INHERITED_TO_DROP and not k.upper().startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "VSCODE_GIT_"))}
        env.update({
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "SSH_ASKPASS_REQUIRE": "never",
            "GIT_SSH_COMMAND": (
                "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes "
                f"-o {self._known_hosts_option()} -o ConnectTimeout=20"
            ),
        })
        if token:
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            })
        return env

    def run_git(
        self,
        args: list[str],
        *,
        token: str | None = None,
        cwd: Path | None = None,
        timeout: float,
        cancel: threading.Event | None = None,
        watch_dir: Path | None = None,
        max_bytes: int | None = None,
    ) -> tuple[str, str]:
        """Run ``git <hardening> <args>``; return (stdout, stderr) or raise ``GitOperationError``."""
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(
            ["git", *self._hardening(), *args],
            cwd=cwd, env=self._env(token), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=flags,
        )
        deadline = time.monotonic() + timeout
        next_size_check = time.monotonic() + 2
        while True:
            try:
                out, err = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    _kill_tree(proc)
                    raise GitOperationError("Cancelled", "cancelled") from None
                if time.monotonic() > deadline:
                    _kill_tree(proc)
                    raise GitOperationError(f"git did not finish within {int(timeout)} s", "timeout") from None
                if watch_dir is not None and max_bytes and time.monotonic() > next_size_check:
                    next_size_check = time.monotonic() + 3
                    if watch_dir.exists() and directory_size(watch_dir) > max_bytes:
                        _kill_tree(proc)
                        raise GitOperationError(
                            f"Repository exceeds the {max_bytes // (1024 * 1024)} MB limit", "too_large") from None
        stdout = out.decode("utf-8", errors="replace")
        stderr = err.decode("utf-8", errors="replace")
        if token:
            stderr = stderr.replace(token, "***")
        if proc.returncode != 0:
            raise _classify(stderr, "ssh" if any("git@" in a for a in args) else "https")
        return stdout, stderr

    # ---- remote operations ------------------------------------------------------------------
    def ls_remote(self, url: str, *, token: str | None, timeout: float,
                  cancel: threading.Event | None = None) -> RemoteInfo:
        stdout, _ = self.run_git(["ls-remote", "--symref", "--", url, "HEAD", "refs/heads/*"],
                                 token=token, timeout=timeout, cancel=cancel)
        info = RemoteInfo(default_branch=None)
        for line in stdout.splitlines():
            symref = re.match(r"^ref:\s+refs/heads/(\S+)\s+HEAD$", line)
            if symref:
                info.default_branch = symref.group(1)
                continue
            parts = line.split("\t")
            if len(parts) == 2 and parts[1].startswith("refs/heads/"):
                name = parts[1][len("refs/heads/"):]
                info.branches.append(name)
                info.heads[name] = parts[0]
        info.branches.sort()
        return info

    def clone(self, url: str, dest: Path, *, branch: str, depth: int, token: str | None, timeout: float,
              max_bytes: int, cancel: threading.Event | None = None) -> None:
        args = ["clone", "--branch", branch, "--single-branch", "--no-tags", "--no-recurse-submodules"]
        if depth > 0:
            args += ["--depth", str(depth)]
        args += ["--", url, str(dest)]
        self.run_git(args, token=token, timeout=timeout, cancel=cancel, watch_dir=dest, max_bytes=max_bytes)
        with git.Repo(dest) as repo, repo.config_writer() as config:
            config.set_value('remote "origin"', "pushurl", PUSH_DISABLED_URL)

    # ---- local inspection (GitPython) ---------------------------------------------------------
    # Every Repo is closed after use: GitPython keeps `git cat-file` helper processes alive,
    # and on Windows they lock pack files, which would block deleting the project later.
    @staticmethod
    def head(path: Path) -> HeadInfo:
        with git.Repo(path) as repo:
            commit = repo.head.commit
            branch = None if repo.head.is_detached else repo.active_branch.name
            return HeadInfo(
                commit=commit.hexsha,
                summary=str(commit.summary)[:200],
                author=str(commit.author.name or "")[:120],
                committed_at=commit.committed_datetime,
                branch=branch,
            )

    @staticmethod
    def status(path: Path, *, limit: int = 200) -> dict:
        with git.Repo(path) as repo:
            porcelain = repo.git.status("--porcelain=v1", "--untracked-files=all")
            push_url = repo.git.config("--get", "remote.origin.pushurl", with_exceptions=False)
        changes = []
        for line in porcelain.splitlines():
            if len(line) > 3:
                changes.append({"status": line[:2].strip() or "?", "path": line[3:]})
        return {
            "is_dirty": bool(changes),
            "changed_files": changes[:limit],
            "changed_count": len(changes),
            "untracked_count": sum(1 for c in changes if c["status"] == "??"),
            "push_disabled": push_url == PUSH_DISABLED_URL,
        }

    @staticmethod
    def recent_commits(path: Path, *, limit: int = 10) -> list[dict]:
        with git.Repo(path) as repo:
            return [
                {"commit": c.hexsha, "summary": str(c.summary)[:200], "author": str(c.author.name or "")[:120],
                 "committed_at": c.committed_datetime.isoformat()}
                for c in repo.iter_commits(max_count=limit)
            ]
