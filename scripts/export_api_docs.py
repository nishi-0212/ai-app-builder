"""Generate docs/API.md (and docs/openapi.json) from the backend's live OpenAPI schema.

Run from the project root:
    backend\\.venv\\Scripts\\python scripts\\export_api_docs.py

The app is built with a throw-away data folder, so this never touches the real database.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

TAG_TITLES = {
    "health": "Health", "users": "Users and usage", "ai": "AI providers and models", "projects": "Projects and files",
    "generation": "Application generation", "github": "GitHub repositories", "modifications": "Code modification",
    "execution": "Execution, testing and AI debugging", "jobs": "Background jobs",
}


def type_of(schema: dict, components: dict) -> str:
    if "$ref" in schema:
        return schema["$ref"].split("/")[-1]
    if "anyOf" in schema:
        return " | ".join(type_of(s, components) for s in schema["anyOf"])
    if schema.get("type") == "array":
        return f"list[{type_of(schema.get('items', {}), components)}]"
    if "enum" in schema:
        return " / ".join(f"`{v}`" for v in schema["enum"])
    return schema.get("type", "any")


def fields(name: str, components: dict) -> list[str]:
    schema = components.get(name, {})
    required = set(schema.get("required", []))
    rows = []
    for prop, spec in schema.get("properties", {}).items():
        desc = (spec.get("description") or "").replace("\n", " ").replace("|", "\\|")
        default = f" (default `{json.dumps(spec['default'])}`)" if "default" in spec else ""
        rows.append(f"| `{prop}` | {type_of(spec, components)} | {'yes' if prop in required else ''} | {desc}{default} |")
    return rows


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(_env_file=None, data_dir=Path(tmp) / "data", workspaces_dir=Path(tmp) / "ws",
                            jwt_secret_key="docs-only-" + "x" * 40, execution_backend="host")
        app = create_app(settings)
        spec = app.openapi()
        app.state.db.dispose()
    components = spec["components"]["schemas"]
    (ROOT / "docs" / "openapi.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")

    by_tag: dict[str, list[tuple[str, str, dict]]] = {}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            by_tag.setdefault((op.get("tags") or ["other"])[0], []).append((method.upper(), path, op))

    lines = [
        "# API reference",
        "",
        f"Generated from the backend's OpenAPI schema ({spec['info']['title']} {spec['info']['version']}) by "
        "`scripts/export_api_docs.py`; the machine-readable schema is in [openapi.json](openapi.json) and the "
        "interactive version at http://localhost:8000/docs while the backend runs.",
        "",
        "**Authentication**: every endpoint except health, register and login needs `Authorization: Bearer "
        "<access_token>` from `POST /api/users/login`. Other users' projects answer 404.",
        "",
        "**Errors** are JSON: `{\"error\": {\"code\": ..., \"message\": ..., \"details\": {...}}}` with status 400 "
        "(invalid or needs explicit approval), 401, 403, 404, 409 (conflict / wrong state / needs consent), "
        "422 (validation), 429 (rate or usage limit), 502/503 (AI providers failed or unavailable).",
        "",
        "**Background jobs**: long operations answer 202 with a `job_id`; follow `GET /api/jobs/{job_id}/events` "
        "(Server-Sent Events) or poll `GET /api/jobs/{job_id}`.",
        "",
        "## Endpoints",
        "",
    ]
    order = list(TAG_TITLES) + sorted(set(by_tag) - set(TAG_TITLES))
    for tag in order:
        if tag not in by_tag:
            continue
        lines += [f"### {TAG_TITLES.get(tag, tag)}", "", "| Method | Path | Summary |", "|---|---|---|"]
        for method, path, op in sorted(by_tag[tag], key=lambda x: (x[1], x[0])):
            summary = (op.get("description") or op.get("summary") or "").strip().split("\n\n")[0].replace("\n", " ")
            lines.append(f"| {method} | `{path}` | {summary.replace('|', '/')} |")
        lines.append("")
    lines += ["## Request bodies", ""]
    seen = set()
    for tag in order:
        for method, path, op in sorted(by_tag.get(tag, []), key=lambda x: (x[1], x[0])):
            ref = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {}).get("$ref")
            if not ref:
                continue
            name = ref.split("/")[-1]
            lines += [f"### `{method} {path}` - {name}", ""]
            if name not in seen:
                lines += ["| Field | Type | Required | Description |", "|---|---|---|---|", *fields(name, components), ""]
                seen.add(name)
            else:
                lines += [f"Same body as above ({name}).", ""]
    (ROOT / "docs" / "API.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote docs/API.md ({sum(len(v) for v in by_tag.values())} operations) and docs/openapi.json")


if __name__ == "__main__":
    main()
