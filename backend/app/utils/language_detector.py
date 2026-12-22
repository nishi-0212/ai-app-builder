"""Map file names to languages. Shared by generation validation and (Phase 3) repository scanning."""

from __future__ import annotations

from pathlib import PurePosixPath

EXTENSION_LANGUAGES: dict[str, str] = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".html": "html", ".htm": "html",
    ".css": "css", ".scss": "scss", ".sass": "sass", ".less": "less",
    ".json": "json", ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".ini": "ini", ".cfg": "ini",
    ".md": "markdown", ".rst": "restructuredtext", ".txt": "text",
    ".sql": "sql", ".sh": "shell", ".env": "dotenv",
    ".java": "java", ".kt": "kotlin", ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php",
    ".cs": "csharp", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".swift": "swift",
    ".vue": "vue", ".svelte": "svelte",
}

SPECIAL_FILES: dict[str, str] = {
    "dockerfile": "dockerfile",
    "makefile": "makefile",
    "requirements.txt": "pip-requirements",
    ".gitignore": "gitignore",
    ".env.example": "dotenv",
    ".dockerignore": "gitignore",
}

# Languages the platform's generator and validator support end-to-end.
SUPPORTED_GENERATION_LANGUAGES = ("python", "javascript", "typescript", "html", "css")


def detect_language(path: str) -> str:
    pure = PurePosixPath(path.replace("\\", "/"))
    name = pure.name.lower()
    if name in SPECIAL_FILES:
        return SPECIAL_FILES[name]
    if name.startswith("requirements") and name.endswith(".txt"):
        return "pip-requirements"
    return EXTENSION_LANGUAGES.get(pure.suffix.lower(), "other")


def is_jsx_like(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in (".jsx", ".tsx")
