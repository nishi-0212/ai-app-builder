"""Recursive repository scan: every file classified, sized and fingerprinted.

Ignored directories (``.git``, ``node_modules``, virtualenvs, build output,
caches...) come from ``file_utils.IGNORED_DIRS``. Symlinks are never followed.
File content is read only up to ``max_parse_bytes``; larger files are listed but
not parsed. Nothing in the repository is executed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.utils.file_utils import iter_project_files
from app.utils.language_detector import detect_language

DEPENDENCY_FILES = {
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "pipfile", "pipfile.lock", "setup.py",
    "setup.cfg", "poetry.lock", "uv.lock", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "bun.lockb", "go.mod", "go.sum", "cargo.toml", "cargo.lock", "pom.xml", "build.gradle", "build.gradle.kts",
    "gemfile", "gemfile.lock", "composer.json", "composer.lock",
}
CONFIG_NAMES = {
    "dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "makefile",
    ".gitignore", ".dockerignore", ".editorconfig", ".env.example", ".env.sample", ".env.template", "alembic.ini",
    "tsconfig.json", "jsconfig.json", ".eslintrc", ".eslintrc.js", ".eslintrc.json", ".eslintrc.cjs",
    ".prettierrc", ".babelrc", "babel.config.js", "tox.ini", "pytest.ini", "mypy.ini", ".flake8", "procfile",
    "nginx.conf", "vercel.json", "netlify.toml", "manage.py",
}
CONFIG_EXTENSIONS = {".toml", ".ini", ".cfg", ".yaml", ".yml", ".conf", ".properties", ".env"}
ASSET_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp", ".avif", ".woff", ".woff2", ".ttf", ".otf",
    ".eot", ".mp3", ".mp4", ".wav", ".ogg", ".webm", ".mov", ".pdf", ".zip", ".gz", ".tar", ".7z",
}
DOC_EXTENSIONS = {".md", ".rst", ".txt", ".adoc"}
SOURCE_LANGUAGES = {
    "python", "javascript", "typescript", "html", "css", "scss", "sass", "less", "sql", "shell", "java", "kotlin",
    "go", "rust", "ruby", "php", "csharp", "c", "cpp", "swift", "vue", "svelte",
}
_TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.py$|^conftest\.py$|\.(test|spec)\.[cm]?[jt]sx?$)")
_TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs", "e2e", "cypress"}


@dataclass
class ScannedFile:
    path: str
    language: str
    category: str
    size: int
    lines: int | None = None
    sha1: str | None = None
    text: str | None = None  # decoded content, only for files small enough to parse


@dataclass
class ScanResult:
    files: list[ScannedFile]
    total_bytes: int
    truncated: bool


def classify(path: str, language: str, *, is_binary: bool) -> str:
    pure = PurePosixPath(path)
    name = pure.name.lower()
    suffix = pure.suffix.lower()
    if suffix in ASSET_EXTENSIONS:
        return "asset"
    if is_binary:
        return "binary"
    if name in DEPENDENCY_FILES or (name.startswith("requirements") and suffix == ".txt"):
        return "dependency"
    if _TEST_NAME.search(name) or any(part.lower() in _TEST_DIRS for part in pure.parts[:-1]):
        return "test" if language in SOURCE_LANGUAGES or suffix in (".py", ".js", ".ts", ".jsx", ".tsx") else "other"
    if name in CONFIG_NAMES or name.startswith((".env", "dockerfile", "docker-compose")) or re.match(
        r"^(vite|webpack|rollup|jest|vitest|next|nuxt|svelte|tailwind|postcss|playwright|astro)\.config\.", name
    ):
        return "config"
    if suffix in DOC_EXTENSIONS or name in ("license", "changelog", "authors", "contributing") or (
        pure.parts and pure.parts[0].lower() == "docs" and language != "python"
    ):
        return "docs"
    if suffix in CONFIG_EXTENSIONS or (suffix == ".json" and language == "json"):
        return "config"
    if language in SOURCE_LANGUAGES:
        return "source"
    return "other"


def scan_repository(root: Path, *, max_files: int, max_parse_bytes: int) -> ScanResult:
    files: list[ScannedFile] = []
    total = 0
    truncated = False
    for rel, full in iter_project_files(root, max_files=max_files + 1):
        if len(files) >= max_files:
            truncated = True
            break
        size = full.stat().st_size
        total += size
        language = detect_language(rel)
        if size <= max_parse_bytes:
            data = full.read_bytes()
            is_binary = b"\x00" in data[:8192]
            scanned = ScannedFile(
                path=rel, language=language, category=classify(rel, language, is_binary=is_binary), size=size,
                sha1=hashlib.sha1(data, usedforsecurity=False).hexdigest(),
            )
            if not is_binary:
                text = data.decode("utf-8", errors="replace")
                scanned.lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
                scanned.text = text
        else:
            scanned = ScannedFile(path=rel, language=language, size=size,
                                  category=classify(rel, language, is_binary=False))
        files.append(scanned)
    return ScanResult(files=files, total_bytes=total, truncated=truncated)
