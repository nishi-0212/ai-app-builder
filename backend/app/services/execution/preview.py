"""Open a built app in the browser: a short-lived, signed preview link.

The link looks like ``/preview/<token>/``. Behind it:

* a running web app (a server started with ``preview=true``) is reached through this process, so the
  browser never needs to reach the app's own port (it is not reachable on a hosted server anyway);
* otherwise, a static site (an ``index.html`` with its files) is served straight from the project folder.

The page is always served with ``Content-Security-Policy: sandbox`` (no ``allow-same-origin``). The browser then
treats it as a separate, unknown site: the project's code cannot read this application's sign-in or call its API
as the user. Requests to the preview carry no cookies or Authorization header to the app.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import jwt

from app.core.exceptions import NotFoundError
from app.services.execution.project_detector import Component

PREFIX = "/preview/"
TOKEN_TYPE = "preview"
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build", "coverage"}
STATIC_ROOT_CANDIDATES = ("", "public", "static", "src", "frontend", "web", "site", "docs")
MAX_FILE_BYTES = 20_000_000
SANDBOX_CSP = "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads"


def make_token(secret: str, project_id: int, user_id: int, ttl_seconds: int) -> str:
    payload = {"typ": TOKEN_TYPE, "pid": project_id, "uid": user_id, "exp": int(time.time()) + int(ttl_seconds)}
    return jwt.encode(payload, secret, algorithm="HS256")


def read_token(secret: str, token: str) -> tuple[int, int]:
    """(project_id, user_id) of a valid preview token; NotFoundError for anything else (expired, forged...)."""
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"], options={"require": ["exp", "typ", "pid", "uid"]})
    except jwt.PyJWTError as exc:
        raise NotFoundError("This preview link has expired. Open the app again from the project's Overview.") from exc
    if payload.get("typ") != TOKEN_TYPE:
        raise NotFoundError("Not a preview link")
    return int(payload["pid"]), int(payload["uid"])


def base_path(token: str) -> str:
    return f"{PREFIX}{token}/"


# ------------------------------------------------------------------------------------------ what to open
def is_vite_command(root: Path, comp: Component, command_key: str) -> bool:
    """A Vite dev server: it gets ``--base`` so its own module URLs already carry the preview prefix."""
    if comp.stack != "node" or not command_key.startswith("npm:"):
        return False
    base = root / comp.path if comp.path else root
    try:
        pkg = json.loads((base / "package.json").read_text(encoding="utf-8", errors="replace"))
        script = pkg.get("scripts", {}).get(command_key.split(":", 1)[1], "")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(script, str) and re.match(r"\s*vite(\s|$)", script) is not None and "build" not in script


def static_root(root: Path, components: list[Component]) -> Path | None:
    """Folder of a static site's ``index.html``, or None (no index.html, or the page needs a build step or a
    server to work, e.g. a Vite/React page)."""
    if any(c.kind == "run" and c.server for comp in components for c in comp.commands):
        return None
    for comp in components:
        if comp.stack == "node" and "vite" in {*comp.dependencies, *comp.dev_dependencies}:
            return None
    for rel in STATIC_ROOT_CANDIDATES:
        folder = root / rel if rel else root
        if (folder / "index.html").is_file():
            return folder
    return None


def resolve_static(folder: Path, path: str) -> Path | None:
    """The file for ``path`` inside ``folder`` (``index.html`` for a folder), never outside it, never hidden files
    or dependency folders."""
    parts = [p for p in path.split("/") if p]
    if any(p.startswith(".") or p in SKIP_DIRS or "\\" in p or ":" in p for p in parts):
        return None
    candidate = (folder.joinpath(*parts) if parts else folder).resolve()
    base = folder.resolve()
    if candidate != base and not candidate.is_relative_to(base):
        return None
    if candidate.is_dir():
        candidate = candidate / "index.html"
    if not candidate.is_file() or candidate.stat().st_size > MAX_FILE_BYTES:
        return None
    return candidate


# ------------------------------------------------------------------------------------------ page rewriting
_ATTR = re.compile(r"""(\s(?:src|href|action|poster|formaction)\s*=\s*["'])/(?!/)""", re.I)
_CSS_URL = re.compile(r"""(url\(\s*["']?)/(?!/)""", re.I)
_HEAD = re.compile(r"<head(\s[^>]*)?>", re.I)


def _shim(base: str) -> str:
    # Root-relative fetch/XHR calls ("/api/items") go to the app, not to this application; storage works in memory
    # (a sandboxed page has no localStorage of its own).
    return ("<script>(function(){var P=" + json.dumps(base) + ";"
            "function f(u){return typeof u==='string'&&u.charAt(0)==='/'&&u.charAt(1)!=='/'&&u.indexOf(P)!==0"
            "?P+u.slice(1):u}"
            "var F=window.fetch;if(F){window.fetch=function(i,o){return F.call(this,f(i),o)}}"
            "var O=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(m,u){"
            "arguments[1]=f(u);return O.apply(this,arguments)};"
            "function M(){var d={};return{getItem:function(k){return Object.prototype.hasOwnProperty.call(d,k)"
            "?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},"
            "clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},"
            "get length(){return Object.keys(d).length}}}"
            "['localStorage','sessionStorage'].forEach(function(n){try{window[n].getItem('x')}catch(e){"
            "try{Object.defineProperty(window,n,{value:M(),configurable:true})}catch(e2){}}})"
            "})();</script>")


def _prefix(text: str, base: str) -> str:
    rest = base[1:]  # base without its leading "/"
    return _ATTR.sub(lambda m: m.group(1) + "/" if text.startswith(rest, m.end()) else m.group(1) + base, text)


def rewrite_html(text: str, base: str) -> str:
    text = rewrite_css(_prefix(text, base), base)
    shim = _shim(base)
    match = _HEAD.search(text)
    return text[:match.end()] + shim + text[match.end():] if match else shim + text


def rewrite_css(text: str, base: str) -> str:
    rest = base[1:]
    return _CSS_URL.sub(lambda m: m.group(1) + "/" if text.startswith(rest, m.end()) else m.group(1) + base, text)


def preview_headers() -> dict[str, str]:
    return {
        "Content-Security-Policy": SANDBOX_CSP,
        "Access-Control-Allow-Origin": "*",  # the sandboxed page's own requests come from an opaque origin
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }
