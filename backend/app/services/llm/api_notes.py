"""Library changes that AI models often get wrong, because the newest versions get installed.

Shared by the prompts that write new apps and the ones that change or fix code, so a fix never "corrects" working
code back to an old API.
"""

CURRENT_API_NOTES = """Current library APIs (the newest versions are installed; older forms fail):
- FastAPI/Starlette templates: templates.TemplateResponse(request, "page.html", {"key": value}) with request FIRST.
  The old TemplateResponse("page.html", {"request": request}) fails with
  "TypeError: cannot use 'tuple' as a dict key". Jinja2Templates needs the "jinja2" package.
- SessionMiddleware: from starlette.middleware.sessions import SessionMiddleware (needs "itsdangerous").
- Async SQLAlchemy needs "greenlet"; "sqlite+aiosqlite" URLs need "aiosqlite". SQLAlchemy 2: DeclarativeBase or
  sqlalchemy.orm.declarative_base, select(...), session.get(Model, id).
- Pydantic 2: model_config = ConfigDict(from_attributes=True) (not orm_mode), field_validator, .model_dump().
  EmailStr needs "email-validator"; FastAPI forms and uploads need "python-multipart".
- Express 5: a catch-all route is app.get("/{*splat}", ...), not app.get("*", ...)."""
