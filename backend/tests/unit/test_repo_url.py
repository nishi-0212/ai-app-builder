from __future__ import annotations

import pytest

from app.core.credentials import CredentialError, TokenCipher, resolve_credential_key
from app.services.github.branch_manager import choose_branch
from app.services.github.repo_url import (
    InvalidRepositoryInput,
    parse_repository_url,
    validate_branch_name,
    validate_token,
)
from app.services.github.repository_manager import GitOperationError, RemoteInfo


@pytest.mark.parametrize(
    ("url", "owner", "name", "protocol", "branch"),
    [
        ("https://github.com/octocat/Hello-World", "octocat", "Hello-World", "https", None),
        ("https://github.com/octocat/Hello-World.git", "octocat", "Hello-World", "https", None),
        ("https://github.com/octocat/Hello-World/", "octocat", "Hello-World", "https", None),
        ("github.com/pallets/flask", "pallets", "flask", "https", None),
        ("https://www.github.com/pallets/flask", "pallets", "flask", "https", None),
        ("https://github.com/vitejs/vite/tree/feature/x-1", "vitejs", "vite", "https", "feature/x-1"),
        ("git@github.com:octocat/Hello-World.git", "octocat", "Hello-World", "ssh", None),
        ("ssh://git@github.com/octocat/Hello-World.git", "octocat", "Hello-World", "ssh", None),
        ("https://github.com/a-b/c.d_e", "a-b", "c.d_e", "https", None),
    ],
)
def test_valid_urls(url: str, owner: str, name: str, protocol: str, branch: str | None) -> None:
    ref = parse_repository_url(url)
    assert (ref.owner, ref.name, ref.protocol, ref.branch_hint) == (owner, name, protocol, branch)
    assert ref.https_url == f"https://github.com/{owner}/{name}.git"


@pytest.mark.parametrize(
    "url",
    [
        "", "   ", "http://github.com/a/b", "https://gitlab.com/a/b", "https://github.com.evil.com/a/b",
        "https://evil.com/github.com/a/b", "https://user:ghp_secret@github.com/a/b", "https://token@github.com/a/b",
        "https://github.com/a", "https://github.com/a/b/issues", "https://github.com/a/b?x=1",
        "https://github.com/a/b#readme", "https://github.com:8443/a/b", "file:///C:/repo", "ext::sh -c touch",
        "https://github.com/-bad/repo", "https://github.com/a/..", "git@evil.com:a/b.git",
        "ssh://root@github.com/a/b.git", "https://github.com/a/b c", "https://github.com/a/b/tree/-x",
        "https://github.com/a/b/tree/a..b",
    ],
)
def test_invalid_urls(url: str) -> None:
    with pytest.raises(InvalidRepositoryInput):
        parse_repository_url(url)


@pytest.mark.parametrize("name", ["main", "feature/login", "release-1.2", "v2_x", "user/a.b"])
def test_valid_branches(name: str) -> None:
    assert validate_branch_name(name) == name


@pytest.mark.parametrize(
    "name", ["", "-delete", "--upload-pack=x", "a..b", "a b", "a~1", "a^", "a:b", "a?", "a*", "a[", "a\\b",
             "/a", "a/", "a.lock", "a/.hidden", "@", "a@{1}", "x" * 300, "a//b", ".a"],
)
def test_invalid_branches(name: str) -> None:
    with pytest.raises(InvalidRepositoryInput):
        validate_branch_name(name)


def test_token_validation() -> None:
    assert validate_token(None) is None
    assert validate_token("  ") is None
    assert validate_token("ghp_" + "a" * 36) == "ghp_" + "a" * 36
    assert validate_token("github_pat_" + "A1_" * 20)
    for bad in ("short", "ghp_abc\r\nX-Injected: 1" + "a" * 30, "tok en" + "a" * 30):
        with pytest.raises(InvalidRepositoryInput):
            validate_token(bad)


def test_choose_branch() -> None:
    remote = RemoteInfo(default_branch="main", branches=["dev", "main"])
    assert choose_branch(None, remote, None) == "main"
    assert choose_branch("dev", remote, None) == "dev"
    with pytest.raises(GitOperationError) as err:
        choose_branch("nope", remote, None)
    assert "dev, main" in err.value.message
    assert choose_branch(None, RemoteInfo(default_branch=None, branches=["x", "master"]), None) == "master"
    with pytest.raises(GitOperationError):
        choose_branch(None, RemoteInfo(default_branch=None), None)


def test_token_cipher_roundtrip(settings) -> None:
    key = resolve_credential_key(settings)
    assert (settings.data_dir / ".credential_key").exists()
    assert resolve_credential_key(settings) == key  # stable across restarts
    cipher = TokenCipher(key)
    secret = "ghp_" + "z" * 36
    encrypted = cipher.encrypt(secret)
    assert secret not in encrypted
    assert cipher.decrypt(encrypted) == secret
    from cryptography.fernet import Fernet

    with pytest.raises(CredentialError):
        TokenCipher(Fernet.generate_key()).decrypt(encrypted)


def test_credential_key_required_in_production(settings) -> None:
    with pytest.raises(RuntimeError):
        resolve_credential_key(settings.model_copy(update={"environment": "production", "credential_encryption_key": None}))


def test_long_platform_generated_secret_becomes_a_valid_key(settings) -> None:
    """Hosting platforms generate random secrets in plain base64 (with + and /), not Fernet's format."""
    from pydantic import SecretStr

    raw = "q7+Zt/0uV3m9Kx2Lr8Yp4Wn6Hc1Jd5Fs0Ga2Eb7Ti9Q="  # 256 random bits, standard base64
    prod = settings.model_copy(update={"environment": "production", "credential_encryption_key": SecretStr(raw)})
    key = resolve_credential_key(prod)
    assert key == resolve_credential_key(prod)  # deterministic: the same secret gives the same key
    assert TokenCipher(key).decrypt(TokenCipher(key).encrypt("ghp_x")) == "ghp_x"
    with pytest.raises(RuntimeError):  # short values are still refused
        resolve_credential_key(settings.model_copy(update={"credential_encryption_key": SecretStr("short")}))



def test_ssh_known_hosts_path_with_spaces_reaches_ssh_intact(tmp_path) -> None:
    """Regression (found live): the data folder "New folder (2)" was split by ssh into two
    known_hosts files, so every SSH connection failed host-key verification.

    Git hands GIT_SSH_COMMAND to a shell; ssh then splits the option value on whitespace
    unless it is in double quotes. So after the shell layer the argument must still carry
    those double quotes. (Checked live against github.com: host key accepted.)"""
    import shlex

    from app.services.github.repository_manager import RepositoryManager

    manager = RepositoryManager(tmp_path / "New folder (2)" / "data")
    args = shlex.split(manager._env(None)["GIT_SSH_COMMAND"])  # what the shell passes to ssh
    expected = manager.known_hosts.resolve().as_posix()
    assert " " in expected
    assert f'UserKnownHostsFile="{expected}"' in args
    assert {"BatchMode=yes", "StrictHostKeyChecking=yes"} <= set(args)
