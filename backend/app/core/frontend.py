"""Serve the built web app (``frontend/dist``) from the API process.

One process then serves everything on one address: ``/api/...`` is the API, ``/docs`` the API
documentation, ``/assets/...`` the built files, and every other path the app's ``index.html``
(the app does its own routing in the browser, so ``/projects/3`` must load it too).
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

# Paths that belong to the API or its documentation: an unknown one is a real 404, never the app page.
_RESERVED = ("api", "docs", "redoc", "openapi.json", "preview")


def mount_frontend(app: FastAPI, dist_dir: Path) -> bool:
    """Mount the built app if it exists. Returns whether it was mounted."""
    dist = dist_dir.resolve()
    index = dist / "index.html"
    if not index.is_file():
        logger.warning("SERVE_FRONTEND is on but %s does not exist; run 'npm run build' in frontend/", index)
        return False
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str, request: Request) -> FileResponse:
        first = path.split("/", 1)[0]
        if first in _RESERVED:
            raise HTTPException(status_code=404, detail="Not found")
        if path:
            # A real file at the top of dist/ (favicon, robots.txt...). resolve() + the parent check
            # keeps "../" tricks from reading anything outside dist/.
            candidate = (dist / path).resolve()
            if candidate.is_file() and candidate.is_relative_to(dist):
                return FileResponse(candidate)
        # index.html must not be cached: it names the current build's asset files.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    logger.info("Serving the web app from %s", dist)
    return True
