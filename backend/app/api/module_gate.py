"""A route of a switched-off module is refused. Runs before every route of the app."""

from __future__ import annotations

from fastapi import HTTPException
from starlette.requests import HTTPConnection

from app.db.session import AsyncSessionLocal
from app.module_registry import MODULES
from app.services.module_state import off_modules

SWITCHED_OFF = "This feature is switched off."
ROUTE_MODULE = {route: module.key for module in MODULES for route in module.routes}


async def refuse_switched_off(connection: HTTPConnection) -> None:
    route = connection.scope.get("route")
    key = ROUTE_MODULE.get(f"{connection.scope.get('method')} {getattr(route, 'path', '')}")
    if key is None:
        return  # an always-on route: nothing is read
    async with AsyncSessionLocal() as db:
        off = await off_modules(db)
    if key in off:
        raise HTTPException(status_code=409, detail=SWITCHED_OFF)
