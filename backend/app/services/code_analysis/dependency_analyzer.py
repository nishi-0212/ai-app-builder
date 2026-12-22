"""Dependency manifests, framework detection, and the internal import graph."""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.services.code_analysis.code_analyzer import FileAnalysis
from app.services.code_analysis.project_scanner import ScannedFile

# dependency name -> (framework/tool, category)
PYTHON_FRAMEWORKS = {
    "fastapi": ("FastAPI", "backend"), "flask": ("Flask", "backend"), "django": ("Django", "backend"),
    "starlette": ("Starlette", "backend"), "tornado": ("Tornado", "backend"), "aiohttp": ("aiohttp", "backend"),
    "sanic": ("Sanic", "backend"), "quart": ("Quart", "backend"), "djangorestframework": ("Django REST framework", "backend"),
    "sqlalchemy": ("SQLAlchemy", "database"), "sqlmodel": ("SQLModel", "database"), "alembic": ("Alembic", "database"),
    "psycopg2": ("PostgreSQL driver", "database"), "psycopg2-binary": ("PostgreSQL driver", "database"),
    "psycopg": ("PostgreSQL driver", "database"), "pymongo": ("MongoDB driver", "database"),
    "pydantic": ("Pydantic", "validation"), "celery": ("Celery", "background jobs"), "rq": ("RQ", "background jobs"),
    "streamlit": ("Streamlit", "frontend"), "gradio": ("Gradio", "frontend"), "jinja2": ("Jinja2", "templating"),
    "pytest": ("pytest", "testing"), "uvicorn": ("Uvicorn", "server"), "gunicorn": ("Gunicorn", "server"),
}
NODE_FRAMEWORKS = {
    "react": ("React", "frontend"), "vue": ("Vue", "frontend"), "svelte": ("Svelte", "frontend"),
    "@angular/core": ("Angular", "frontend"), "next": ("Next.js", "frontend"), "nuxt": ("Nuxt", "frontend"),
    "solid-js": ("Solid", "frontend"), "vite": ("Vite", "build"), "webpack": ("webpack", "build"),
    "express": ("Express", "backend"), "koa": ("Koa", "backend"), "fastify": ("Fastify", "backend"),
    "@nestjs/core": ("NestJS", "backend"), "hono": ("Hono", "backend"),
    "mongoose": ("Mongoose", "database"), "sequelize": ("Sequelize", "database"), "prisma": ("Prisma", "database"),
    "@prisma/client": ("Prisma", "database"), "typeorm": ("TypeORM", "database"), "drizzle-orm": ("Drizzle", "database"),
    "jest": ("Jest", "testing"), "vitest": ("Vitest", "testing"), "mocha": ("Mocha", "testing"),
    "@playwright/test": ("Playwright", "testing"), "cypress": ("Cypress", "testing"),
    "tailwindcss": ("Tailwind CSS", "styling"), "electron": ("Electron", "desktop"),
    "react-router-dom": ("React Router", "frontend"), "@reduxjs/toolkit": ("Redux Toolkit", "state"),
    "redux": ("Redux", "state"), "socket.io": ("Socket.IO", "realtime"), "typescript": ("TypeScript", "language"),
}
FILE_MARKERS = [
    (re.compile(r"(^|/)manage\.py$"), "Django", "backend"),
    (re.compile(r"(^|/)next\.config\.[cm]?[jt]s$"), "Next.js", "frontend"),
    (re.compile(r"(^|/)vite\.config\.[cm]?[jt]s$"), "Vite", "build"),
    (re.compile(r"(^|/)angular\.json$"), "Angular", "frontend"),
    (re.compile(r"(^|/)Dockerfile$", re.I), "Docker", "deployment"),
    (re.compile(r"(^|/)(docker-)?compose\.ya?ml$", re.I), "Docker Compose", "deployment"),
    (re.compile(r"^\.github/workflows/.+\.ya?ml$"), "GitHub Actions", "ci"),
    (re.compile(r"(^|/)schema\.prisma$"), "Prisma", "database"),
]


@dataclass
class Manifest:
    path: str
    ecosystem: str  # python | node
    dependencies: list[str] = field(default_factory=list)
    dev_dependencies: list[str] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "ecosystem": self.ecosystem, "dependencies": self.dependencies,
                                "dev_dependencies": self.dev_dependencies}
        if self.scripts:
            data["scripts"] = self.scripts
        if self.details:
            data.update(self.details)
        return data


def _req_name(spec: str) -> str | None:
    match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    return match.group(1).lower().replace("_", "-") if match else None


def parse_manifests(files: list[ScannedFile]) -> list[Manifest]:
    manifests: list[Manifest] = []
    for f in files:
        if f.text is None:
            continue
        name = PurePosixPath(f.path).name.lower()
        try:
            if name.startswith("requirements") and name.endswith(".txt"):
                deps = [n for raw in f.text.splitlines()
                        if (line := raw.split("#")[0].strip()) and not line.startswith("-") and (n := _req_name(line))]
                manifest = Manifest(f.path, "python")
                (manifest.dev_dependencies if "dev" in name or "test" in name else manifest.dependencies).extend(deps)
                manifests.append(manifest)
            elif name == "pyproject.toml":
                data = tomllib.loads(f.text)
                project = data.get("project", {})
                manifest = Manifest(f.path, "python", details={})
                manifest.dependencies = [n for s in project.get("dependencies", []) if (n := _req_name(str(s)))]
                for group in list(project.get("optional-dependencies", {}).values()) + \
                        list(data.get("dependency-groups", {}).values()):
                    manifest.dev_dependencies += [n for s in group if isinstance(s, str) and (n := _req_name(s))]
                poetry = data.get("tool", {}).get("poetry", {})
                manifest.dependencies += [k.lower() for k in poetry.get("dependencies", {}) if k.lower() != "python"]
                for group in poetry.get("group", {}).values():
                    manifest.dev_dependencies += [k.lower() for k in group.get("dependencies", {})]
                if project.get("scripts"):
                    manifest.details["console_scripts"] = project["scripts"]
                if project.get("requires-python"):
                    manifest.details["requires_python"] = project["requires-python"]
                manifests.append(manifest)
            elif name == "pipfile":
                data = tomllib.loads(f.text)
                manifests.append(Manifest(f.path, "python", [k.lower() for k in data.get("packages", {})],
                                          [k.lower() for k in data.get("dev-packages", {})]))
            elif name == "package.json":
                data = json.loads(f.text)
                if not isinstance(data, dict):
                    continue
                manifest = Manifest(
                    f.path, "node",
                    sorted((data.get("dependencies") or {}).keys()),
                    sorted((data.get("devDependencies") or {}).keys()),
                    {k: str(v) for k, v in (data.get("scripts") or {}).items()},
                )
                for key in ("name", "main", "module", "type", "bin", "engines", "workspaces"):
                    if data.get(key):
                        manifest.details[key] = data[key]
                manifests.append(manifest)
        except (ValueError, tomllib.TOMLDecodeError, AttributeError, TypeError):
            manifests.append(Manifest(f.path, "python" if name.endswith(".toml") else "node",
                                      details={"error": "could not be parsed"}))
    return manifests


def detect_frameworks(manifests: list[Manifest], files: list[ScannedFile]) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for manifest in manifests:
        table = PYTHON_FRAMEWORKS if manifest.ecosystem == "python" else NODE_FRAMEWORKS
        for dep in manifest.dependencies + manifest.dev_dependencies:
            if dep in table:
                display, category = table[dep]
                found.setdefault(display, {"name": display, "category": category,
                                           "evidence": f"'{dep}' in {manifest.path}"})
    for f in files:
        for pattern, display, category in FILE_MARKERS:
            if pattern.search(f.path):
                found.setdefault(display, {"name": display, "category": category, "evidence": f"file {f.path}"})
    order = ["backend", "frontend", "database", "build", "testing"]
    return sorted(found.values(), key=lambda d: (order.index(d["category"]) if d["category"] in order else 99, d["name"]))


# ---- internal import graph -------------------------------------------------------------------------------------

_JS_RESOLVE = ("", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", "/index.js", "/index.jsx", "/index.ts", "/index.tsx")


def package_mains(files: list[ScannedFile]) -> dict[str, str]:
    """Package directory ("" for the root) -> the file its package.json "main" names, if it exists.

    Lets ``require('..')`` / ``import x from './pkg'`` resolve to the package's entry file.
    """
    paths = {f.path for f in files}
    mains: dict[str, str] = {}
    for f in files:
        if PurePosixPath(f.path).name != "package.json" or not f.text:
            continue
        try:
            main = json.loads(f.text).get("main")
        except (ValueError, AttributeError):
            continue
        if not isinstance(main, str) or not main.strip():
            continue
        directory = str(PurePosixPath(f.path).parent) if "/" in f.path else ""
        parts = [] if not directory else directory.split("/")
        for piece in main.strip().split("/"):
            if piece == "..":
                if parts:
                    parts.pop()
            elif piece not in (".", ""):
                parts.append(piece)
        stem = "/".join(parts)
        hit = next((stem + ext for ext in _JS_RESOLVE if stem + ext in paths), None)
        if hit:
            mains[directory] = hit
    return mains


def internal_import_graph(analyses: dict[str, FileAnalysis], mains: dict[str, str] | None = None) -> dict[str, list[str]]:
    """file -> project files it imports (Python modules and relative JS/TS imports; ``mains`` from
    :func:`package_mains` resolves imports of a package directory)."""
    mains = mains or {}
    paths = set(analyses)
    graph: dict[str, list[str]] = {}
    for path, analysis in analyses.items():
        directory = PurePosixPath(path).parent.parts if "/" in path else ()
        targets: set[str] = set()
        for spec in analysis.imports:
            if path.endswith(".py"):
                level = len(spec) - len(spec.lstrip("."))
                module = spec.lstrip(".").split(".") if spec.lstrip(".") else []
                bases = [directory[: len(directory) - (level - 1)]] if level else \
                    [directory[:i] for i in range(len(directory), -1, -1)]
                for base in bases:
                    for candidate_parts in (module, module[:-1]):
                        if not candidate_parts:
                            continue
                        stem = "/".join((*base, *candidate_parts))
                        hit = next((c for c in (f"{stem}.py", f"{stem}/__init__.py") if c in paths), None)
                        if hit:
                            targets.add(hit)
                            break
                    else:
                        continue
                    break
            elif spec.startswith("."):
                parts = list(directory)
                for piece in spec.split("/"):
                    if piece == "..":
                        if parts:
                            parts.pop()
                    elif piece not in (".", ""):
                        parts.append(piece)
                stem = "/".join(parts)
                hit = next((stem + ext for ext in _JS_RESOLVE if stem and stem + ext in paths), None)
                if hit is None and mains.get(stem) in paths:
                    hit = mains[stem]
                if hit:
                    targets.add(hit)
        targets.discard(path)
        if targets:
            graph[path] = sorted(targets)
    return graph


def most_imported(graph: dict[str, list[str]], limit: int = 10) -> list[dict[str, Any]]:
    counts = Counter(target for targets in graph.values() for target in targets)
    return [{"path": p, "imported_by": n} for p, n in counts.most_common(limit)]
