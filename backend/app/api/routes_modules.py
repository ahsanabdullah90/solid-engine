"""The list of switchable modules, for the screens."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.module_registry import MODULES

router = APIRouter(prefix="/api/modules", tags=["modules"])


class ModuleRead(BaseModel):
    key: str
    name: str
    needs: list[str]
    on: bool


@router.get("", response_model=list[ModuleRead])
async def list_modules() -> list[ModuleRead]:
    """Every module that can be switched off. Switching is not built yet, so all are on."""
    return [ModuleRead(key=m.key, name=m.name, needs=list(m.needs), on=True) for m in MODULES]
