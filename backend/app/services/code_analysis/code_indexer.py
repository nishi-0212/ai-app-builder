"""Build the code index of a repository and its structured summary.

``build_index`` is CPU/disk work (run it in a worker thread); ``persist_index``
stores one ``CodeFile`` row per file, which Phase 4's context retrieval queries.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import delete

from app.database.connection import Database
from app.models.repository import CodeFile
from app.services.code_analysis.code_analyzer import FileAnalysis, analyze_file
from app.services.code_analysis.dependency_analyzer import (
    detect_frameworks,
    internal_import_graph,
    package_mains,
    most_imported,
    parse_manifests,
)
from app.services.code_analysis.project_scanner import ScannedFile, scan_repository

WELL_KNOWN_ENTRIES = {
    "main.py": "conventional Python entry file", "app.py": "conventional Python application file",
    "manage.py": "Django management entry point", "wsgi.py": "WSGI server entry", "asgi.py": "ASGI server entry",
    "__main__.py": "package entry point (python -m)", "server.js": "conventional Node.js server file",
    "server.ts": "conventional Node.js server file", "index.js": "conventional Node.js entry file",
    "app.js": "conventional Node.js application file", "index.html": "web page entry",
    "main.js": "front-end entry", "main.jsx": "front-end entry", "main.ts": "front-end entry",
    "main.tsx": "front-end entry", "index.jsx": "front-end entry", "index.tsx": "front-end entry",
}
LIST_LIMIT = 300


@dataclass
class IndexResult:
    files: list[ScannedFile]
    analyses: dict[str, FileAnalysis]
    summary: dict[str, Any]


def build_index(root: Path, *, max_files: int, max_parse_bytes: int) -> IndexResult:
    scan = scan_repository(root, max_files=max_files, max_parse_bytes=max_parse_bytes)
    analyses = {f.path: analyze_file(f.path, f.text) for f in scan.files if f.category in ("source", "test", "config")
                or f.path.endswith(".prisma")}
    summary = summarize(scan.files, analyses, total_bytes=scan.total_bytes, truncated=scan.truncated)
    return IndexResult(scan.files, analyses, summary)


def persist_index(db: Database, project_id: int, result: IndexResult) -> None:
    with db.session() as session:
        session.execute(delete(CodeFile).where(CodeFile.project_id == project_id))
        for f in result.files:
            analysis = result.analyses.get(f.path)
            session.add(CodeFile(
                project_id=project_id, path=f.path, language=f.language, category=f.category, size=f.size,
                lines=f.lines, sha1=f.sha1,
                parse_status=analysis.parse_status if analysis else ("skipped" if f.text is None else "unsupported"),
                symbols=(analysis.symbols or None) if analysis else None,
                imports=(analysis.imports or None) if analysis else None,
                facts=analysis.facts() if analysis else None,
            ))


def _entry_points(files: list[ScannedFile], analyses: dict[str, FileAnalysis], manifests) -> list[dict[str, str]]:  # noqa: ANN001
    entries: dict[str, list[str]] = defaultdict(list)
    test_paths = {f.path for f in files if f.category == "test"}
    for path, analysis in analyses.items():
        if path in test_paths:
            continue  # e.g. app.listen() inside a test is not an application entry point
        for hint in analysis.entry_hints:
            entries[path].append(hint)
    for f in files:
        pure = PurePosixPath(f.path)
        depth = len(pure.parts)
        if f.category in ("source", "config") and pure.name in WELL_KNOWN_ENTRIES and (
            depth <= 2 or pure.parts[-2] in ("src", "app", "backend", "frontend", "server", "public")
        ):
            entries[f.path].append(WELL_KNOWN_ENTRIES[pure.name])
    for m in manifests:
        prefix = f"{PurePosixPath(m.path).parent}/" if "/" in m.path else ""
        if m.ecosystem == "node":
            for key in ("main", "module"):
                if isinstance(m.details.get(key), str):
                    entries[prefix + m.details[key].lstrip("./")].append(f"package.json '{key}'")
            for script in ("start", "dev", "serve"):
                if script in m.scripts:
                    entries[f"npm run {script} ({m.path})"].append(m.scripts[script][:120])
        for name, target in (m.details.get("console_scripts") or {}).items():
            entries[f"{name} ({m.path})"].append(f"console script -> {target}")
    ranked = sorted(entries.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return [{"path": p, "reasons": sorted(set(r))} for p, r in ranked[:40]]


def _modules(files: list[ScannedFile], analyses: dict[str, FileAnalysis]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for f in files:
        if f.category not in ("source", "test"):
            continue
        parts = PurePosixPath(f.path).parent.parts if "/" in f.path else ()
        key = "/".join(parts[:2]) if parts else "(root)"
        group = groups.setdefault(key, {"path": key, "files": 0, "lines": 0, "languages": Counter(), "symbols": 0,
                                        "test_files": 0})
        group["files"] += 1
        group["lines"] += f.lines or 0
        group["languages"][f.language] += 1
        group["test_files"] += f.category == "test"
        if f.path in analyses:
            group["symbols"] += len(analyses[f.path].symbols)
    ranked = sorted(groups.values(), key=lambda g: -g["lines"])[:30]
    for g in ranked:
        g["languages"] = dict(g["languages"].most_common())
    return ranked


def summarize(
    files: list[ScannedFile], analyses: dict[str, FileAnalysis], *, total_bytes: int, truncated: bool
) -> dict[str, Any]:
    by_language: dict[str, dict[str, int]] = {}
    categories = Counter(f.category for f in files)
    for f in files:
        if f.category in ("source", "test"):
            stats = by_language.setdefault(f.language, {"files": 0, "lines": 0})
            stats["files"] += 1
            stats["lines"] += f.lines or 0
    manifests = parse_manifests([f for f in files if f.category == "dependency"])
    # Routes/models declared in test files are test scaffolding, not the application's API:
    # they stay in the per-file index but are left out of the summary.
    test_paths = {f.path for f in files if f.category == "test"}
    routes = [dict(r, file=path) for path, a in analyses.items() if path not in test_paths for r in a.routes]
    models = [dict(m, file=path) for path, a in analyses.items() if path not in test_paths for m in a.models]
    test_only = sum(len(a.routes) + len(a.models) for path, a in analyses.items() if path in test_paths)
    syntax_errors = [{"file": p, "error": a.error} for p, a in analyses.items() if a.parse_status == "syntax_error"]
    graph = internal_import_graph(analyses, package_mains(files))
    test_frameworks = sorted({
        fw for m in manifests for dep in m.dependencies + m.dev_dependencies
        for key, fw in (("pytest", "pytest"), ("jest", "Jest"), ("vitest", "Vitest"), ("mocha", "Mocha"),
                        ("@playwright/test", "Playwright"), ("cypress", "Cypress")) if dep == key
    })
    notes = []
    if truncated:
        notes.append(f"Only the first {len(files)} files were indexed (file limit reached)")
    skipped = sum(1 for f in files if f.text is None and f.category not in ("asset", "binary"))
    if skipped:
        notes.append(f"{skipped} large file(s) were listed but not parsed")
    if test_only:
        notes.append(f"{test_only} route(s)/model(s) defined only in test files are not listed")
    return {
        "stats": {
            "files": len(files),
            "bytes": total_bytes,
            "lines_of_code": sum(v["lines"] for v in by_language.values()),
            "by_category": dict(categories.most_common()),
            "by_language": dict(sorted(by_language.items(), key=lambda kv: -kv[1]["lines"])),
            "parsed_files": sum(1 for a in analyses.values() if a.parse_status == "parsed"),
        },
        "primary_language": max(by_language, key=lambda k: by_language[k]["lines"]) if by_language else None,
        "frameworks": detect_frameworks(manifests, files),
        "dependency_files": [m.as_dict() for m in manifests],
        "entry_points": _entry_points(files, analyses, manifests),
        "config_files": sorted(f.path for f in files if f.category == "config")[:LIST_LIMIT],
        "api_routes": sorted(routes, key=lambda r: (r["file"], r["line"]))[:LIST_LIMIT],
        "database_models": sorted(models, key=lambda m: (m["file"], m["line"]))[:LIST_LIMIT],
        "modules": _modules(files, analyses),
        "core_files": most_imported(graph),
        "tests": {"files": categories.get("test", 0), "frameworks": test_frameworks},
        "docs": sorted(f.path for f in files if PurePosixPath(f.path).name.lower().startswith("readme"))[:20],
        "syntax_errors": syntax_errors[:50],
        "notes": notes,
    }
