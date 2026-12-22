"""Safe filesystem helpers for AI-proposed paths.

Everything an AI model proposes is untrusted. A relative path is accepted only
if it stays inside the project directory and is a valid, ordinary file name on
Windows (and POSIX). Writes refuse to follow links out of the project.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

# Directories never listed, scanned or written by the platform.
IGNORED_DIRS = frozenset(
    {
        ".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build", "coverage",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache", ".next", ".nuxt", ".parcel-cache",
        ".idea", ".vscode", ".tox", "htmlcov", ".turbo", ".svelte-kit",
    }
)

# Directories a generated file may never be placed in (VCS internals, installed
# packages, interpreter caches).
WRITE_BLOCKED_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"})

# Names Windows reserves regardless of extension (CON.txt is still CON).
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_INVALID_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
# Generated projects contain source and config only: never executables or scripts
# that Windows would run on double-click.
BLOCKED_EXTENSIONS = frozenset(
    {
        ".exe", ".dll", ".com", ".scr", ".msi", ".msp", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe",
        ".wsf", ".wsh", ".lnk", ".url", ".reg", ".hta", ".cpl", ".jar", ".so", ".dylib", ".sys", ".pif",
    }
)
MAX_PATH_LENGTH = 200
MAX_SEGMENT_LENGTH = 100
MAX_DEPTH = 10


class UnsafePathError(ValueError):
    """A proposed path would escape the project or is not a valid file name."""


def normalize_relative_path(raw: str) -> str:
    """Validate an untrusted relative file path and return it in ``a/b/c.ext`` form."""
    if not isinstance(raw, str):
        raise UnsafePathError("path must be a string")
    path = raw.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if not path:
        raise UnsafePathError("path is empty")
    if len(path) > MAX_PATH_LENGTH:
        raise UnsafePathError(f"path is longer than {MAX_PATH_LENGTH} characters")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path) or path.startswith("//"):
        raise UnsafePathError("absolute paths are not allowed")
    if path.endswith("/"):
        raise UnsafePathError("path must name a file, not a directory")
    parts = path.split("/")
    if len(parts) > MAX_DEPTH:
        raise UnsafePathError(f"path is nested deeper than {MAX_DEPTH} levels")
    for index, part in enumerate(parts):
        if part in ("", ".", ".."):
            raise UnsafePathError("path must not contain empty, '.' or '..' segments")
        if len(part) > MAX_SEGMENT_LENGTH:
            raise UnsafePathError("a path segment is too long")
        if _INVALID_CHARS.search(part):
            raise UnsafePathError(f"invalid character in '{part}'")
        if part.endswith((" ", ".")):
            raise UnsafePathError(f"'{part}' ends with a space or dot (invalid on Windows)")
        if part.split(".")[0].lower() in _WINDOWS_RESERVED:
            raise UnsafePathError(f"'{part}' is a reserved device name on Windows")
        if index < len(parts) - 1 and part.lower() in WRITE_BLOCKED_DIRS:
            raise UnsafePathError(f"writing inside '{part}/' is not allowed")
    if PurePosixPath(path).suffix.lower() in BLOCKED_EXTENSIONS:
        raise UnsafePathError(f"files of type '{PurePosixPath(path).suffix}' may not be generated")
    return path


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``root``; raise if the result escapes ``root``.

    ``resolve()`` follows existing symlinks/junctions, so a link planted inside
    the project that points elsewhere is caught here as well.
    """
    clean = normalize_relative_path(relative)
    root_resolved = root.resolve()
    target = (root_resolved / clean).resolve()
    if not target.is_relative_to(root_resolved):
        raise UnsafePathError("path resolves outside the project directory")
    return target


def write_text_file(root: Path, relative: str, content: str, *, max_bytes: int) -> tuple[Path, int, str]:
    """Write a UTF-8 file inside ``root`` atomically. Returns (path, bytes, sha256)."""
    data = content.encode("utf-8")
    if len(data) > max_bytes:
        raise UnsafePathError(f"generated file is {len(data)} bytes; the limit is {max_bytes}")
    target = resolve_inside(root, relative)
    if target.exists() and (target.is_dir() or target.is_symlink()):
        raise UnsafePathError("target exists and is not a regular file")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-check after mkdir: a parent could have been a link.
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise UnsafePathError("path resolves outside the project directory")
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, target)
    return target, len(data), hashlib.sha256(data).hexdigest()


def read_text_file(root: Path, relative: str, *, max_bytes: int) -> str:
    target = resolve_inside(root, relative)
    if not target.is_file():
        raise FileNotFoundError(relative)
    size = target.stat().st_size
    if size > max_bytes:
        raise UnsafePathError(f"file is {size} bytes; the limit for reading is {max_bytes}")
    return target.read_bytes().decode("utf-8", errors="replace")


def iter_project_files(root: Path, *, max_files: int = 5000) -> Iterator[tuple[str, Path]]:
    """Yield (relative posix path, absolute path) for regular files, skipping ignored dirs and links."""
    root = root.resolve()
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not os.path.islink(os.path.join(current, d)))
        for name in sorted(files):
            full = Path(current) / name
            if full.is_symlink() or not full.is_file():
                continue
            yield full.relative_to(root).as_posix(), full
            count += 1
            if count >= max_files:
                return


def _make_writable_and_retry(func, path, _exc):  # noqa: ANN001
    # Git marks object files read-only on Windows, which makes rmtree fail.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree_within(path: Path, allowed_parent: Path) -> bool:
    """Delete ``path`` only if it is strictly inside ``allowed_parent``. Returns True if deleted."""
    target = path.resolve()
    parent = allowed_parent.resolve()
    if target == parent or not target.is_relative_to(parent):
        raise UnsafePathError("refusing to delete a directory outside the workspace")
    if not target.exists():
        return False
    shutil.rmtree(target, onexc=_make_writable_and_retry)
    return True


def slugify(text: str, *, max_length: int = 40, fallback: str = "project") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = slug[:max_length].strip("-")
    return slug or fallback
