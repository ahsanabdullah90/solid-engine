"""A route of a switched-off module is refused. Runs before every route of the app."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from app.db.session import AsyncSessionLocal
from app.module_registry import MODULES
from app.services.module_state import off_modules

SWITCHED_OFF = "This feature is switched off."
ROUTE_MODULE = {route: module.key for module in MODULES for route in module.routes}


class SwitchedOff(HTTPException):
    """409 that also says which module, so the screens can tell it from other refusals."""

    def __init__(self, module: str) -> None:
        super().__init__(status_code=409, detail=SWITCHED_OFF)
        self.module = module


async def switched_off_handler(request: Request, exc: SwitchedOff) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": SWITCHED_OFF, "module": exc.module})


async def refuse_switched_off(connection: HTTPConnection) -> None:
    route = connection.scope.get("route")
    key = ROUTE_MODULE.get(f"{connection.scope.get('method')} {getattr(route, 'path', '')}")
    if key is None:
        return  # an always-on route: nothing is read
    async with AsyncSessionLocal() as db:
        off = await off_modules(db)
    if key in off:
        raise SwitchedOff(key)
