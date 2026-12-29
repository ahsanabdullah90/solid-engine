from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LinkTargetType
from app.db.models_rules import SmartRule
from app.db.session import get_db
from app.modules.rules.feedback_learning import recompute_project_centroid, simulate_smart_rules
from app.services.executor import MoveConflictPolicy

router = APIRouter(prefix="/api", tags=["smart-rules-and-learning"])


class SmartRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    priority: int = Field(default=100, ge=-(2**31), le=2**31 - 1)  # what the column holds
    path_prefix: str | None = None
    filename_glob: str | None = None
    ext: str | None = None
    keyword_any: list[str] = Field(default_factory=list)
    target_type: LinkTargetType
    target_id: uuid.UUID
    auto_move_folder: str | None = None


class SmartRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    priority: int
    enabled: bool
    path_prefix: str | None
    filename_glob: str | None
    ext: str | None
    keyword_any: list[str]
    target_type: LinkTargetType
    target_id: uuid.UUID
    auto_move_folder: str | None
    hit_count: int
    created_from_feedback: bool
    created_at: datetime


class RuleSimulateRequest(BaseModel):
    root_id: uuid.UUID | None = None
    rule_id: uuid.UUID | None = None
    limit: int = Field(default=200, ge=1, le=1000)
    conflict_policy: MoveConflictPolicy = MoveConflictPolicy.RENAME_NEW


@router.get("/rules", response_model=list[SmartRuleRead])
async def list_smart_rules(db: AsyncSession = Depends(get_db)) -> list[SmartRule]:
    stmt = select(SmartRule).order_by(SmartRule.priority.desc(), SmartRule.hit_count.desc())
    return list((await db.scalars(stmt)).all())


@router.post("/rules", response_model=SmartRuleRead, status_code=status.HTTP_201_CREATED)
async def create_smart_rule(
    payload: SmartRuleCreate, db: AsyncSession = Depends(get_db)
) -> SmartRule:
    rule = SmartRule(**payload.model_dump())
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


@router.patch("/rules/{rule_id}/toggle", response_model=SmartRuleRead)
async def toggle_smart_rule(rule_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> SmartRule:
    rule = await db.get(SmartRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="SmartRule not found.")
    rule.enabled = not rule.enabled
    await db.commit()
    await db.refresh(rule)
    return rule


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_smart_rule(rule_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    rule = await db.get(SmartRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="SmartRule not found.")
    await db.delete(rule)
    await db.commit()


@router.post("/rules/simulate")
async def dry_run_smart_rules(
    payload: RuleSimulateRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Evaluate SmartRules against tracked assets in read-only dry-run mode."""
    return await simulate_smart_rules(
        db,
        root_id=payload.root_id,
        rule_id=payload.rule_id,
        limit=payload.limit,
        conflict_policy=payload.conflict_policy,
    )


@router.post("/projects/{project_id}/recompute-centroid")
async def trigger_centroid_recompute(
    project_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    updated = await recompute_project_centroid(db, project_id)
    return {"project_id": str(project_id), "centroid_updated": updated}
