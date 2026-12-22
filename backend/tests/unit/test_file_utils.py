from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.utils.file_utils import (
    UnsafePathError,
    iter_project_files,
    normalize_relative_path,
    read_text_file,
    remove_tree_within,
    resolve_inside,
    slugify,
    write_text_file,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("app/main.py", "app/main.py"),
        ("./src/index.js", "src/index.js"),
        ("src\\components\\App.jsx", "src/components/App.jsx"),
        ("  README.md ", "README.md"),
        ("build/notes.txt", "build/notes.txt"),
    ],
)
def test_normalize_accepts_ordinary_paths(raw: str, expected: str) -> None:
    assert normalize_relative_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "../escape.py",
        "app/../../escape.py",
        "/etc/passwd",
        "C:/Windows/system32/x.py",
        "C:evil.py",
        "\\\\server\\share\\x.py",
        "app//main.py",
        "app/./main.py",
        "",
        "dir/",
        "CON.txt",
        "src/nul",
        "lpt1.py",
        "bad|name.py",
        "what?.py",
        "trailing.",
        "space /x.py",
        ".git/config",
        "node_modules/react/index.js",
        "deep/" * 11 + "x.py",
        "run.bat",
        "scripts/install.ps1",
        "tool.exe",
        "x" * 201,
    ],
)
def test_normalize_rejects_unsafe_paths(raw: str) -> None:
    with pytest.raises(UnsafePathError):
        normalize_relative_path(raw)


def test_write_read_and_hash(tmp_path: Path) -> None:
    path, size, digest = write_text_file(tmp_path, "pkg/mod.py", "print('hi')\n", max_bytes=1000)
    assert path == (tmp_path / "pkg" / "mod.py").resolve()
    assert size == len("print('hi')\n")
    assert len(digest) == 64
    assert read_text_file(tmp_path, "pkg/mod.py", max_bytes=1000) == "print('hi')\n"
    # no temp files left behind
    assert [p.name for p in (tmp_path / "pkg").iterdir()] == ["mod.py"]


def test_write_enforces_size_limit(tmp_path: Path) -> None:
    with pytest.raises(UnsafePathError):
        write_text_file(tmp_path, "big.txt", "x" * 11, max_bytes=10)
    assert not (tmp_path / "big.txt").exists()


def test_symlink_escape_is_blocked(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    link = project / "linked"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # Symlinks need Developer Mode on Windows; directory junctions do not and
        # are the more common escape vector there anyway.
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    with pytest.raises(UnsafePathError):
        resolve_inside(project, "linked/evil.py")
    with pytest.raises(UnsafePathError):
        write_text_file(project, "linked/evil.py", "x", max_bytes=100)
    assert not (outside / "evil.py").exists()


def test_iter_skips_ignored_directories(tmp_path: Path) -> None:
    for rel in ("a.py", "src/b.js", "node_modules/x/index.js", ".git/HEAD", "__pycache__/a.pyc", ".venv/x.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    assert [rel for rel, _ in iter_project_files(tmp_path)] == ["a.py", "src/b.js"]


def test_remove_tree_only_inside_parent(tmp_path: Path) -> None:
    parent = tmp_path / "workspaces"
    victim = parent / "u1" / "p1"
    victim.mkdir(parents=True)
    (victim / "f.txt").write_text("x")
    readonly = victim / "ro.txt"
    readonly.write_text("x")
    readonly.chmod(0o444)  # git objects are read-only on Windows
    with pytest.raises(UnsafePathError):
        remove_tree_within(tmp_path, parent)
    with pytest.raises(UnsafePathError):
        remove_tree_within(parent, parent)
    assert remove_tree_within(victim, parent) is True
    assert not victim.exists()
    assert remove_tree_within(victim, parent) is False


def test_slugify() -> None:
    assert slugify("Create a TODO app!!") == "create-a-todo-app"
    assert slugify("???") == "project"
