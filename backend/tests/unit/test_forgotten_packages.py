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


def test_test_client_gets_httpx_unless_the_standard_extra_brings_it(tmp_path):
    _write(tmp_path, {"requirements.txt": "fastapi\nuvicorn\npytest\n", "main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
                      "tests/test_main.py": "from fastapi.testclient import TestClient\n"})
    assert detect_components(tmp_path)[0].forgotten == ["httpx"]
    (tmp_path / "requirements.txt").write_text("fastapi[standard]\npytest\n")
    assert detect_components(tmp_path)[0].forgotten == []


def test_every_new_app_is_planned_as_a_web_app_with_pages():
    from app.services.generation import architecture_generator, code_generator, file_planner, requirement_extractor

    for system in (architecture_generator.SYSTEM, file_planner.SYSTEM, code_generator.SYSTEM):
        assert "backend AND a frontend" in system and "static/index.html" in system
    assert "CLI" not in architecture_generator.SYSTEM
    assert "web application" in requirement_extractor.SYSTEM


def test_an_app_counts_as_started_only_once_it_answers():
    import socket
    import threading

    from app.services.execution.execution_service import _listening

    silent = socket.socket(); silent.bind(("127.0.0.1", 0)); silent.listen()  # accepts, never answers (like Docker early on)
    assert _listening(silent.getsockname()[1]) is False

    web = socket.socket(); web.bind(("127.0.0.1", 0)); web.listen()

    def answer():
        conn, _ = web.accept(); conn.recv(100); conn.sendall(b"HTTP/1.0 200 OK\r\n\r\n"); conn.close()

    threading.Thread(target=answer, daemon=True).start()
    assert _listening(web.getsockname()[1]) is True
    silent.close(); web.close()
