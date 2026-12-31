"""The diagnostics file the owner can hand to someone. Always on: it is part of health."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.module_registry import MODULES
from app.services.diagnostics import diagnostics_text

router = APIRouter(prefix="/api", tags=["diagnostics"])


class Diagnostics(Answer):
    text: str


@router.get("/diagnostics", response_model=Diagnostics)
async def diagnostics(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    """Built when asked for. It is not kept and not sent anywhere."""
    return {"text": await diagnostics_text(db, tuple(module.key for module in MODULES))}
