"""What a request may not do, looked at before any route: come from another site, or be larger
than the route takes."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

OTHER_SITE = "This can only be asked by the Control Center."
TOO_LARGE = "The file is too large."


def from_another_site(headers: Mapping[str, str], trusted: set[str]) -> bool:
    """A browser says where a request comes from, for a GET too. Without the header (curl, our
    own scripts) nothing is said, and the other rules still apply."""
    site = headers.get("sec-fetch-site", "").lower()
    if site == "cross-site":
        return True
    return site == "same-site" and headers.get("origin") not in trusted


class UploadLimit:
    """Refuse a too large upload before the form parser has stored it all.

    ``limit_for`` gives the most bytes a path takes, or None for a path without a limit. A
    stated length is refused at once; what arrives is counted, since a length may be missing
    or wrong.
    """

    def __init__(self, app: ASGIApp, limit_for) -> None:
        self.app = app
        self.limit_for = limit_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = self.limit_for(scope["path"]) if scope["type"] == "http" else None
        if limit is None or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        stated = dict(scope["headers"]).get(b"content-length", b"")
        if stated.isdigit() and int(stated) > limit:
            await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413, detail=TOO_LARGE)
            return message

        await self.app(scope, counted, send)
