from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import Asset
from app.db.session import get_db
from app.modules.sorting.workflow import run_file_workflow

router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


class ClassifyResult(Answer):
    asset_id: str
    final_status: str | None
    proposal_id: str | None
    classification: dict[str, Any] | None


@router.post("/assets/{asset_id}/classify", response_model=ClassifyResult)
async def classify_asset_now(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run the LangGraph classification workflow on demand for a single asset."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    # End this request's transaction first: on a new install the workflow creates its tables
    # with indexes built CONCURRENTLY, which waits for every open transaction, this one too.
    await db.commit()
    result = await run_file_workflow(str(asset_id))
    return {
        "asset_id": str(asset_id),
        "final_status": result.get("final_status"),
        "proposal_id": result.get("proposal_id"),
        "classification": result.get("classification"),
    }
