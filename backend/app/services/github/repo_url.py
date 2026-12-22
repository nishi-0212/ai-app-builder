"""Validation of user-supplied repository URLs, branch names and access tokens.

All three end up on a git command line or in an HTTP header, so they are checked
strictly: GitHub hosts only, no embedded credentials, no option-like values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

GITHUB_HOST = "github.com"
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_]{20,255}$")


class InvalidRepositoryInput(ValueError):
    pass


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str
    protocol: str  # "https" | "ssh"
    branch_hint: str | None = None  # from a /tree/<branch> URL

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def https_url(self) -> str:
        return f"https://{GITHUB_HOST}/{self.owner}/{self.name}.git"

    @property
    def web_url(self) -> str:
        return f"https://{GITHUB_HOST}/{self.owner}/{self.name}"

    @property
    def ssh_url(self) -> str:
        return f"git@{GITHUB_HOST}:{self.owner}/{self.name}.git"

    @property
    def clone_url(self) -> str:
        return self.ssh_url if self.protocol == "ssh" else self.https_url


def _owner_repo(owner: str, repo: str) -> tuple[str, str]:
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _OWNER.match(owner):
        raise InvalidRepositoryInput(f"'{owner}' is not a valid GitHub user or organisation name")
    if not _REPO.match(repo) or repo in (".", ".."):
        raise InvalidRepositoryInput(f"'{repo}' is not a valid GitHub repository name")
    return owner, repo


def parse_repository_url(raw: str) -> RepoRef:
    """Accept https://github.com/o/r(.git), github.com/o/r, .../tree/<branch>, git@github.com:o/r.git, ssh://git@github.com/o/r.git."""
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidRepositoryInput("Repository URL is required")
    url = raw.strip()
    if len(url) > 500 or any(c.isspace() for c in url) or any(ord(c) < 32 for c in url):
        raise InvalidRepositoryInput("Repository URL contains invalid characters")

    scp = re.match(r"^git@github\.com:([^/]+)/([^/]+?)/?$", url, re.I)
    if scp:
        owner, repo = _owner_repo(scp.group(1), scp.group(2))
        return RepoRef(owner, repo, "ssh")

    if url.lower().startswith("github.com/"):
        url = "https://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "ssh"):
        raise InvalidRepositoryInput("Only https:// and SSH GitHub URLs are supported")
    if parts.password or (parts.username and scheme == "https"):
        raise InvalidRepositoryInput(
            "Do not put credentials in the URL; provide a personal access token in the 'token' field instead"
        )
    if scheme == "ssh" and parts.username not in ("git",):
        raise InvalidRepositoryInput("SSH URLs must use the 'git' user (ssh://git@github.com/owner/repo.git)")
    host = (parts.hostname or "").lower()
    if host not in (GITHUB_HOST, "www.github.com"):
        raise InvalidRepositoryInput("Only repositories hosted on github.com are supported")
    if parts.port not in (None, 22 if scheme == "ssh" else 443):
        raise InvalidRepositoryInput("Custom ports are not supported")
    if parts.query or parts.fragment:
        raise InvalidRepositoryInput("Repository URL must not contain a query string or fragment")

    segments = [unquote(s) for s in parts.path.strip("/").split("/") if s]
    if len(segments) < 2:
        raise InvalidRepositoryInput("Repository URL must look like https://github.com/<owner>/<repository>")
    owner, repo = _owner_repo(segments[0], segments[1])
    branch_hint = None
    if len(segments) > 2:
        if scheme == "https" and segments[2] == "tree" and len(segments) > 3:
            branch_hint = validate_branch_name("/".join(segments[3:]))
        else:
            raise InvalidRepositoryInput("Use the repository's main URL (https://github.com/<owner>/<repository>)")
    return RepoRef(owner, repo, scheme, branch_hint)


def validate_branch_name(raw: str) -> str:
    """git check-ref-format rules, plus: must not look like a command-line option."""
    name = raw.strip()
    problems = (
        not name,
        len(name) > 255,
        name.startswith(("-", "/", ".")),
        name.endswith(("/", ".", ".lock")),
        ".." in name,
        "//" in name,
        "@{" in name,
        name == "@",
        bool(re.search(r"[\x00-\x20\x7f~^:?*\[\\]", name)),
        any(part.startswith(".") or part.endswith(".lock") for part in name.split("/")),
    )
    if any(problems):
        raise InvalidRepositoryInput(f"'{raw}' is not a valid branch name")
    return name


def validate_token(raw: str | None) -> str | None:
    if raw is None:
        return None
    token = raw.strip()
    if not token:
        return None
    if not _TOKEN.match(token):
        raise InvalidRepositoryInput("The access token format is not valid (expected a GitHub personal access token)")
    return token
