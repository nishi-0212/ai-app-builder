"""Codebase understanding engine: scanning, syntax-aware analysis, dependencies, summary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.code_analysis.code_analyzer import analyze_file
from app.services.code_analysis.code_indexer import build_index
from app.services.code_analysis.project_scanner import classify, scan_repository

FASTAPI_APP = '''from fastapi import APIRouter, FastAPI
from sqlalchemy.orm import DeclarativeBase, Mapped
from .db import get_db

router = APIRouter(prefix="/items")
app = FastAPI()


class Base(DeclarativeBase):
    pass


class Item(Base):
    __tablename__ = "items"
    id: Mapped[int]


class Service:
    def run(self):
        pass


@router.get("/{item_id}")
async def read_item(item_id: int):
    return {}


@app.post("/login")
def login():
    return {}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app)
'''


def test_python_analysis() -> None:
    a = analyze_file("app/main.py", FASTAPI_APP)
    assert a.parse_status == "parsed"
    names = {(s["name"], s["kind"], s.get("parent")) for s in a.symbols}
    assert {("Item", "class", None), ("run", "method", "Service"), ("read_item", "function", None)} <= names
    assert {(r["method"], r["path"]) for r in a.routes} == {("GET", "/items/{item_id}"), ("POST", "/login")}
    assert [(m["name"], m["kind"]) for m in a.models] == [("Item", "sqlalchemy")]  # not the DeclarativeBase
    assert "creates the FastAPI application" in a.entry_hints
    assert "runs as a script (__main__ guard)" in a.entry_hints
    assert {".db", "fastapi", "sqlalchemy.orm", "uvicorn"} == set(a.imports)


def test_flask_and_django() -> None:
    flask = analyze_file("app.py", "from flask import Flask, Blueprint\nbp = Blueprint('x', __name__, url_prefix='/api')\n"
                         "app = Flask(__name__)\ndb = None\n@bp.route('/users', methods=['GET', 'POST'])\ndef users(): pass\n"
                         "class User(db.Model):\n    id = 1\n")
    assert {(r["method"], r["path"]) for r in flask.routes} == {("GET", "/api/users"), ("POST", "/api/users")}
    assert flask.models[0]["kind"] == "flask-sqlalchemy"
    django = analyze_file("shop/urls.py", "from django.urls import path\nfrom . import views\n"
                          "urlpatterns = [path('products/', views.list_products)]\n")
    assert django.routes == [{"method": "ANY", "path": "/products/", "handler": "views.list_products", "line": 3}]
    models = analyze_file("shop/models.py", "from django.db import models\nclass Product(models.Model):\n    name = 1\n")
    assert models.models[0] == {"name": "Product", "kind": "django", "line": 2}
    sqlmodel = analyze_file("m.py", "from sqlmodel import SQLModel\nclass Hero(SQLModel, table=True):\n    id: int\n"
                            "class HeroRead(SQLModel):\n    id: int\n")
    assert [m["name"] for m in sqlmodel.models] == ["Hero"]
    inherited = analyze_file("m.py", "from sqlmodel import Field, SQLModel\nclass UserBase(SQLModel):\n    email: str\n"
                             "class User(UserBase, table=True):\n    id: int\nclass UserCreate(UserBase):\n    pw: str\n")
    assert [(m["name"], m["kind"]) for m in inherited.models] == [("User", "sqlmodel")]


def test_javascript_typescript_analysis() -> None:
    js = analyze_file("server.js", 'const express = require("express");\nimport mongoose from "mongoose";\n'
                      'const app = express();\nconst router = express.Router();\n'
                      'app.get("/health", (req, res) => res.send("ok"));\nrouter.post("/users", create);\n'
                      'const User = mongoose.model("User", schema);\nexport function helper() {}\napp.listen(3000);\n')
    assert {(r["method"], r["path"]) for r in js.routes} == {("GET", "/health"), ("POST", "/users")}
    assert js.models == [{"name": "User", "kind": "mongoose", "line": 7}]
    assert js.imports == ["express", "mongoose"]
    assert "calls app.listen()" in js.entry_hints
    assert any(s["name"] == "helper" and s.get("exported") for s in js.symbols)

    jsx = analyze_file("src/App.jsx", 'import React from "react";\nimport "./App.css";\n'
                       "export default function App() { return <div>Hi</div> }\n"
                       "const Card = ({title}) => <section>{title}</section>;\nconst add = (a, b) => a + b;\n")
    kinds = {s["name"]: s["kind"] for s in jsx.symbols}
    assert kinds == {"App": "component", "Card": "component", "add": "function"}

    nest = analyze_file("src/cats.controller.ts", '@Controller("cats")\nexport class CatsController {\n'
                        "  @Get()\n  findAll(): string[] { return [] }\n  @Post(':id/feed')\n  feed() {}\n}\n"
                        "@Entity()\nexport class Cat { id: number }\ninterface Props { a: number }\n")
    assert {(r["method"], r["path"]) for r in nest.routes} == {("GET", "/cats"), ("POST", "/cats/:id/feed")}
    assert [m["name"] for m in nest.models] == ["Cat"]
    assert ("Props", "interface") in {(s["name"], s["kind"]) for s in nest.symbols}


def test_syntax_errors_are_reported_not_fatal() -> None:
    assert analyze_file("a.py", "def x(:\n").parse_status == "syntax_error"
    broken = analyze_file("a.tsx", "export const X = () => <div>{</div>\n")
    assert broken.parse_status == "syntax_error" and broken.error.startswith("line 1")
    assert analyze_file("a.go", "package main").parse_status == "unsupported"
    assert analyze_file("a.py", None).parse_status == "skipped"


def test_prisma_models() -> None:
    a = analyze_file("prisma/schema.prisma", "datasource db {}\nmodel User {\n  id Int @id\n}\nmodel Post {\n}\n")
    assert [m["name"] for m in a.models] == ["User", "Post"]


@pytest.mark.parametrize(
    ("path", "language", "expected"),
    [
        ("app/main.py", "python", "source"), ("tests/test_api.py", "python", "test"),
        ("src/App.test.jsx", "javascript", "test"), ("conftest.py", "python", "test"),
        ("requirements.txt", "pip-requirements", "dependency"), ("frontend/package.json", "json", "dependency"),
        ("package-lock.json", "json", "dependency"), ("Dockerfile", "dockerfile", "config"),
        ("vite.config.js", "javascript", "config"), (".env.example", "dotenv", "config"),
        ("config/settings.yaml", "yaml", "config"), ("README.md", "markdown", "docs"),
        ("docs/guide.rst", "restructuredtext", "docs"), ("public/logo.png", "other", "asset"),
        ("LICENSE", "other", "docs"),
    ],
)
def test_classification(path: str, language: str, expected: str) -> None:
    assert classify(path, language, is_binary=False) == expected


def test_scanner_ignores_and_limits(tmp_path: Path) -> None:
    for rel, data in {"a.py": b"x = 1\n", "node_modules/x/i.js": b"x", ".git/HEAD": b"ref", "big.py": b"#" * 5000,
                      "bin.dat": b"\x00\x01binary", "dist/out.js": b"x"}.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    scan = scan_repository(tmp_path, max_files=100, max_parse_bytes=1000)
    by_path = {f.path: f for f in scan.files}
    assert set(by_path) == {"a.py", "big.py", "bin.dat"}
    assert by_path["a.py"].lines == 1 and by_path["a.py"].text == "x = 1\n"
    assert by_path["big.py"].text is None  # listed, not parsed
    assert by_path["bin.dat"].category == "binary" and by_path["bin.dat"].text is None
    assert scan_repository(tmp_path, max_files=2, max_parse_bytes=1000).truncated is True


def make_fullstack(root: Path) -> None:
    files = {
        "README.md": "# Shop\nA demo shop.\n",
        "backend/requirements.txt": "fastapi==0.110\nsqlalchemy>=2\nuvicorn[standard]\n# comment\n",
        "backend/requirements-dev.txt": "pytest\n",
        "backend/app/__init__.py": "",
        "backend/app/main.py": FASTAPI_APP.replace("from .db import get_db", "from .db import get_db\nfrom app import models"),
        "backend/app/db.py": "def get_db():\n    pass\n",
        "backend/app/models.py": "from .db import get_db\n",
        "backend/tests/test_main.py": "from app.main import app\nfrom fastapi import FastAPI\nt = FastAPI()\n"
                                      "@t.get('/fake')\ndef fake(): pass\n\ndef test_x():\n    assert app\n",
        "frontend/package.json": json.dumps({"name": "shop-ui", "scripts": {"dev": "vite", "build": "vite build"},
                                             "dependencies": {"react": "^18.2.0", "react-dom": "^18.2.0"},
                                             "devDependencies": {"vite": "^5.0.0", "vitest": "^1.0.0"}}),
        "frontend/index.html": "<html><body><script type='module' src='/src/main.jsx'></script></body></html>",
        "frontend/src/main.jsx": "import { createRoot } from 'react-dom/client';\nimport App from './App';\n"
                                 "createRoot(document.getElementById('root')).render(<App />);\n",
        "frontend/src/App.jsx": "import { api } from './api';\nexport default function App() { return <div/> }\n",
        "frontend/src/api.js": "export const api = () => fetch('/api/items');\n",
        "frontend/vite.config.js": "export default {}\n",
        "docker-compose.yml": "services: {}\n",
    }
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def test_full_index_summary(tmp_path: Path) -> None:
    make_fullstack(tmp_path)
    summary = build_index(tmp_path, max_files=1000, max_parse_bytes=100_000).summary
    frameworks = {f["name"]: f for f in summary["frameworks"]}
    assert {"FastAPI", "SQLAlchemy", "Uvicorn", "pytest", "React", "Vite", "Vitest", "Docker Compose"} <= set(frameworks)
    assert frameworks["FastAPI"]["evidence"] == "'fastapi' in backend/requirements.txt"
    assert summary["primary_language"] in ("python", "javascript")
    deps = {d["path"]: d for d in summary["dependency_files"]}
    assert deps["backend/requirements.txt"]["dependencies"] == ["fastapi", "sqlalchemy", "uvicorn"]
    assert deps["backend/requirements-dev.txt"]["dev_dependencies"] == ["pytest"]
    assert deps["frontend/package.json"]["scripts"]["dev"] == "vite"
    entries = {e["path"] for e in summary["entry_points"]}
    assert {"backend/app/main.py", "frontend/src/main.jsx", "frontend/index.html", "npm run dev (frontend/package.json)"} <= entries
    assert {(r["method"], r["path"], r["file"]) for r in summary["api_routes"]} == {
        ("GET", "/items/{item_id}", "backend/app/main.py"), ("POST", "/login", "backend/app/main.py")}
    assert [(m["name"], m["file"]) for m in summary["database_models"]] == [("Item", "backend/app/main.py")]
    assert summary["tests"] == {"files": 1, "frameworks": ["Vitest", "pytest"]}
    assert "docker-compose.yml" in summary["config_files"] and "frontend/vite.config.js" in summary["config_files"]
    assert summary["docs"] == ["README.md"]
    assert "1 route(s)/model(s) defined only in test files are not listed" in summary["notes"]
    core = {c["path"]: c["imported_by"] for c in summary["core_files"]}
    assert core["backend/app/db.py"] == 2  # imported by main.py and models.py
    assert core["frontend/src/api.js"] == 1
    assert core["backend/app/main.py"] == 1  # imported by the test (via app.main from backend/)
    assert {m["path"] for m in summary["modules"]} >= {"backend/app", "frontend/src"}
