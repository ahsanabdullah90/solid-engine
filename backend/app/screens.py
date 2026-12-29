"""The built screens (``frontend/dist``), served by the API itself.

The launchers build them and open the app here, so no second program serves the screen.
Development still uses Vite (``npm run dev``), which passes ``/api`` and ``/ws`` on to the API.

Only ``/``, the files in ``assets/`` and the three files from ``frontend/public`` are served.
There is no catch-all: any other address, ``/api`` and ``/ws`` among them, is answered as before.
"""

from __future__ import annotations

from pathlib import Path

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Route

from app.config import REPO_ROOT

SCREENS_DIR = REPO_ROOT / "frontend" / "dist"
PUBLIC_FILES = ("logo.ico", "logo.webp", "manifest.json")
# Said here, not guessed: a Windows registry can call .js "text/plain", and no screen then runs.
TYPES = {
    ".css": "text/css",
    ".html": "text/html",
    ".ico": "image/x-icon",
    ".js": "text/javascript",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
# The page is asked for again each time, so an update shows at once. A file in assets/ carries a
# hash of its content in its name, so it never changes.
ASK_AGAIN = "no-cache"
# The page is not to be shown inside another page, nor taken for another type.
PAGE_HEADERS = {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}
KEEP = "public, max-age=31536000, immutable"
NOT_BUILT = """<!doctype html><html lang="en"><meta charset="utf-8">
<title>Solid Engine</title>
<h1>The screens are not built yet</h1>
<p>Close Solid Engine and start it again with SolidEngine.bat (or start.sh): it builds them.</p>
<p>By hand: run <code>npm run build</code> in the <code>frontend</code> folder.</p>
"""


def _file(path: Path, cache: str) -> Response:
    if not path.is_file():
        return PlainTextResponse("Not found", status_code=404, headers={"Cache-Control": ASK_AGAIN})
    media_type = TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache})


def screen_routes(dist: Path = SCREENS_DIR) -> list[BaseRoute]:
    """The screen's addresses, to add last. Plain routes: no module switch applies to them."""

    async def page(_: Request) -> Response:
        index = dist / "index.html"
        if not index.is_file():
            headers = {"Cache-Control": ASK_AGAIN, **PAGE_HEADERS}
            return HTMLResponse(NOT_BUILT, status_code=503, headers=headers)
        answer = _file(index, ASK_AGAIN)
        answer.headers.update(PAGE_HEADERS)
        return answer

    async def asset(request: Request) -> Response:
        # Matched against what is in the folder: the request never becomes a path by itself.
        folder = dist / "assets"
        name = request.path_params["name"]
        found = {p.name: p for p in folder.iterdir()} if folder.is_dir() else {}
        return _file(found.get(name, folder / ".missing"), KEEP)

    def public(name: str) -> Route:
        async def answer(_: Request) -> Response:
            return _file(dist / name, ASK_AGAIN)

        return Route(f"/{name}", answer)

    routes = [Route("/", page), Route("/assets/{name}", asset)]
    return [*routes, *(public(name) for name in PUBLIC_FILES)]
