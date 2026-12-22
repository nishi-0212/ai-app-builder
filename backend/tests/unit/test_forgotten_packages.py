"""Packages the code clearly uses but its requirements forgot are installed too (the files are not changed)."""

from __future__ import annotations

from app.services.execution.project_detector import detect_components


def _write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def test_async_sqlalchemy_without_greenlet_gets_it(tmp_path):
    _write(tmp_path, {
        "requirements.txt": "fastapi\nuvicorn\nsqlalchemy\n",
        "main.py": "from fastapi import FastAPI, Form\nfrom pydantic import EmailStr\napp = FastAPI()\n",
        "app/db.py": "from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine\n"
                     "engine = create_async_engine('sqlite+aiosqlite:///./app.db')\n",
    })
    comp = detect_components(tmp_path)[0]
    assert comp.forgotten == ["greenlet", "aiosqlite", "email-validator", "python-multipart"]
    step = next(s for s in comp.install if "forgot" in s.label)
    assert step.argv[-4:] == comp.forgotten
    assert (tmp_path / "requirements.txt").read_text() == "fastapi\nuvicorn\nsqlalchemy\n"  # unchanged


def test_nothing_is_added_when_the_requirements_already_cover_it(tmp_path):
    _write(tmp_path, {
        "requirements.txt": "fastapi\nsqlalchemy[asyncio]\naiosqlite\npydantic[email]\npython-multipart\n",
        "main.py": "from sqlalchemy.ext.asyncio import create_async_engine\nfrom pydantic import EmailStr\n"
                   "from fastapi import Form\ne = create_async_engine('sqlite+aiosqlite://')\n",
    })
    comp = detect_components(tmp_path)[0]
    assert comp.forgotten == []
    assert not any("forgot" in s.label for s in comp.install)


def test_session_middleware_gets_itsdangerous(tmp_path):
    _write(tmp_path, {"requirements.txt": "fastapi\nuvicorn\n",
                      "main.py": "from starlette.middleware.sessions import SessionMiddleware\n"})
    assert detect_components(tmp_path)[0].forgotten == ["itsdangerous"]


def test_templates_get_jinja2(tmp_path):
    _write(tmp_path, {"requirements.txt": "fastapi\n",
                      "main.py": "from fastapi.templating import Jinja2Templates\nt = Jinja2Templates('templates')\n"})
    assert detect_components(tmp_path)[0].forgotten == ["jinja2"]
