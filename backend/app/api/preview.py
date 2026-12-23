"""Open a built app in the browser: ``GET /api/projects/{id}/preview`` says how, ``/preview/<token>/...`` serves it.

See ``app/services/execution/preview.py`` for the safety rules (signed short-lived link, sandboxed page).
"""

from __future__ import annotations

import asyncio
import functools
import mimetypes
from collections import OrderedDict
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from app.api.deps import CurrentUser, get_owned_project
from app.core.exceptions import AuthenticationError, NotFoundError
from app.core.security import decode_access_token
from app.models.execution import ACTIVE_EXECUTION_STATUSES, Execution
from app.models.project import Project
from app.services.execution import preview
from app.services.execution.project_detector import detect_components

router = APIRouter(tags=["preview"])

STATIC_LINK_SECONDS = 2 * 3600
MAX_BODY_BYTES = 10_000_000
# "cookie": the browser never sends this site's cookies on; the app's own cookies are kept on the server (_jar).
# "authorization" is passed on: only the app's own page script can set it (it can't read this site's sign-in).
DROP_REQUEST = {"host", "cookie", "origin", "referer", "accept-encoding", "content-length",
                "connection", "upgrade", "te", "trailer", "transfer-encoding", "keep-alive", "proxy-authorization"}
DROP_RESPONSE = {"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive", "set-cookie",
                 "content-security-policy", "x-frame-options", "access-control-allow-origin",
                 "access-control-allow-credentials", "strict-transport-security", "cache-control"}


# The running app's cookies (e.g. its sign-in session), kept here because the sandboxed page can't store cookies.
# One jar per running app (project and port); only the most recent jars are kept.
_JARS: OrderedDict[tuple[int, int], dict[str, str]] = OrderedDict()
MAX_JARS, MAX_COOKIES = 200, 50
# Where an app that has nothing at "/" usually keeps its start page.
START_PAGES = ("static/index.html", "index.html", "public/index.html", "docs")


def _jar(project_id: int, port: int) -> dict[str, str]:
    key = (project_id, port)
    jar = _JARS.pop(key, None) or {}
    _JARS[key] = jar
    while len(_JARS) > MAX_JARS:
        _JARS.popitem(last=False)
    return jar


def _remember_cookies(jar: dict[str, str], set_cookie_headers: list[str]) -> None:
    for header in set_cookie_headers:
        try:
            parsed = SimpleCookie()
            parsed.load(header)
        except CookieError:
            continue
        for name, morsel in parsed.items():
            gone = morsel["max-age"] in ("0", "-1") or "1970" in (morsel["expires"] or "")
            if gone or morsel.value == "":
                jar.pop(name, None)
            elif name in jar or len(jar) < MAX_COOKIES:
                jar[name] = morsel.value


@router.get("/api/projects/{project_id}/preview")
async def preview_info(project_id: int, user: CurrentUser, request: Request) -> dict[str, Any]:
    """How this project opens in the browser: ``static_url`` for a static site (ready now), or the web app command
    to start with ``POST /run`` and ``preview=true`` (its link then appears as ``preview_url`` in ``/status``)."""
    def work() -> dict[str, Any]:
        with request.app.state.db.session() as session:
            project = get_owned_project(session, session.merge(user), project_id)
            root = Path(project.path)
            if not root.is_dir():
                raise NotFoundError("The project folder does not exist on disk")
            components = detect_components(root)
            server = next(((comp, c) for comp in components for c in comp.commands if c.kind == "run" and c.server),
                          None)
            static = preview.static_root(root, components)
            token = preview.make_token(request.app.state.jwt_secret, project.id, project.user_id, STATIC_LINK_SECONDS)
            return {
                "static_url": preview.base_path(token) if static else None,
                "web_app": {"component": server[0].path, "stack": server[0].stack, "command": server[1].key,
                            "label": server[1].label} if server else None,
            }
    return await asyncio.to_thread(work)


@router.get("/preview/{token}", include_in_schema=False)
async def preview_root(token: str) -> RedirectResponse:
    return RedirectResponse(preview.base_path(token), status_code=307)


@router.api_route("/preview/{token}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                  include_in_schema=False)
async def preview_page(token: str, path: str, request: Request) -> Response:
    headers = preview.preview_headers()
    if request.method == "OPTIONS":  # the sandboxed page's own cross-origin checks
        headers.update({"Access-Control-Allow-Methods": "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS",
                        "Access-Control-Allow-Headers": request.headers.get("access-control-request-headers", "*"),
                        "Access-Control-Max-Age": "600"})
        return Response(status_code=204, headers=headers)
    try:
        project_id, user_id = preview.read_token(request.app.state.jwt_secret, token)
        target = await asyncio.to_thread(_target, request, project_id, user_id)
    except NotFoundError as exc:
        return _message(str(exc), headers)
    base = preview.base_path(token)
    if target["port"]:
        response = await _proxy(request, target, path, base, headers, project_id)
        if path == "" and request.method == "GET" and response.status_code == 404:
            for page in START_PAGES:  # nothing at "/": open the app's real start page instead
                probe = await _proxy(request, target, page, base, headers, project_id, probe=True)
                if probe.status_code == 200:
                    return RedirectResponse(base + page, status_code=307, headers=headers)
        return response
    if target["static"] is None:
        return _message("The app isn't running. Start it again from the project's Overview.", headers)
    file = preview.resolve_static(target["static"], path)
    if file is None or request.method not in ("GET", "HEAD"):
        return _message("Not found in this app.", headers, status=404)
    media = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    data = await asyncio.to_thread(file.read_bytes)
    return _shaped(data, media, base, headers, 200)


def _target(request: Request, project_id: int, user_id: int) -> dict[str, Any]:
    with request.app.state.db.session() as session:
        project = session.get(Project, project_id)
        if project is None or project.user_id != user_id:
            raise NotFoundError("This preview link is no longer valid.")
        active = session.scalars(select(Execution).where(
            Execution.project_id == project.id, Execution.status.in_(ACTIVE_EXECUTION_STATUSES),
            Execution.kind == "run")).first()
        d = (active.details or {}) if active else {}
        if active and d.get("preview") and d.get("port"):
            return {"port": int(d["port"]), "keep_prefix": bool(d.get("preview_keep_prefix")), "static": None}
        root = Path(project.path)
        static = preview.static_root(root, detect_components(root)) if root.is_dir() else None
        return {"port": None, "keep_prefix": False, "static": static}


@functools.cache
def _tls():
    """Built once: making it loads every trusted certificate (over a second on Windows), and a page asks for
    dozens of files. Each request still gets its own client, so cookies never pass between users."""
    return httpx.create_ssl_context()


async def _proxy(request: Request, target: dict[str, Any], path: str, base: str, headers: dict[str, str],
                 project_id: int, *, probe: bool = False) -> Response:
    upstream_path = (base + path) if target["keep_prefix"] else ("/" + path)
    url = f"http://127.0.0.1:{target['port']}{upstream_path}"
    if request.url.query:
        url += "?" + request.url.query
    if probe:
        url = url.split("?", 1)[0]
    body = b"" if probe else await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _message("That request is too large for the preview.", headers, status=413)
    sent = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST}
    auth = next((k for k in sent if k.lower() == "authorization"), None)
    if auth and _is_our_sign_in(request, sent[auth]):
        del sent[auth]  # this site's own sign-in never reaches the app
    sent["accept-encoding"] = "identity"
    jar = _jar(project_id, target["port"])
    if jar:
        sent["cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
    try:
        tls = await asyncio.to_thread(_tls)
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=3.0), follow_redirects=False,
                                     verify=tls) as client:
            upstream = await client.request("GET" if probe else request.method, url, headers=sent, content=body or None)
    except httpx.ConnectError:
        return _message("The app is still starting (or has stopped). Wait a moment and reload.", headers, status=502)
    except httpx.HTTPError as exc:
        return _message(f"The app did not answer: {type(exc).__name__}", headers, status=502)
    _remember_cookies(jar, upstream.headers.get_list("set-cookie"))
    out = {k: v for k, v in upstream.headers.items() if k.lower() not in DROP_RESPONSE}
    location = out.get("location")
    if location:  # keep redirects inside the preview
        local = f"http://127.0.0.1:{target['port']}"
        if location.startswith(local):
            location = location[len(local):] or "/"
        if location.startswith("/") and not location.startswith("//") and not location.startswith(base):
            out["location"] = base + location[1:]
        else:
            out["location"] = location
    out.update(headers)
    media = (upstream.headers.get("content-type") or "").split(";")[0].strip().lower()
    return _shaped(upstream.content, media, base, out, upstream.status_code, content_type=upstream.headers.get("content-type"))


def _is_our_sign_in(request: Request, value: str) -> bool:
    token = value.split(" ", 1)[1].strip() if value.lower().startswith("bearer ") else ""
    if not token:
        return False
    try:
        decode_access_token(token, request.app.state.jwt_secret, request.app.state.settings)
    except AuthenticationError:
        return False
    return True


def _shaped(data: bytes, media: str, base: str, headers: dict[str, str], status: int,
            content_type: str | None = None) -> Response:
    if media == "text/html":
        text = preview.rewrite_html(data.decode("utf-8", errors="replace"), base)
        return Response(text.encode("utf-8"), status_code=status, headers=headers, media_type="text/html; charset=utf-8")
    if media == "text/css":
        text = preview.rewrite_css(data.decode("utf-8", errors="replace"), base)
        return Response(text.encode("utf-8"), status_code=status, headers=headers, media_type="text/css; charset=utf-8")
    return Response(data, status_code=status, headers=headers, media_type=content_type or media or None)


def _message(text: str, headers: dict[str, str], status: int = 404) -> HTMLResponse:
    from html import escape

    page = ("<!doctype html><meta charset='utf-8'><title>Preview</title><body style=\"font:15px system-ui;"
            "color:#34211b;background:#eef4f9;display:grid;place-items:center;height:100vh;margin:0\">"
            f"<p style='max-width:420px;text-align:center'>{escape(text, quote=False)}</p></body>")
    return HTMLResponse(page, status_code=status, headers=headers)
