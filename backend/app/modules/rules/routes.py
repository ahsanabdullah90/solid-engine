from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import suggestions
from app.db.models import Category, LinkTargetType, Project, Suggestion
from app.db.models_rules import SmartRule
from app.db.session import get_db
from app.modules.rules import files
from app.modules.rules.feedback_learning import recompute_project_centroid, simulate_smart_rules
from app.services.approvals import allowed_move_roots, is_allowed_move_folder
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
    check_pending: bool
    checked_at: datetime | None
    matched_files: int | None
    filed_there: int | None
    right_count: int = 0  # answers of this rule the owner agreed with
    wrong_count: int = 0  # and took back


class RuleSimulateRequest(BaseModel):
    root_id: uuid.UUID | None = None
    rule_id: uuid.UUID | None = None
    limit: int = Field(default=200, ge=1, le=1000)
    conflict_policy: MoveConflictPolicy = MoveConflictPolicy.RENAME_NEW


async def _read(db: AsyncSession, rules: list[SmartRule]) -> list[SmartRuleRead]:
    """Rules as the screen gets them, each with how the owner judged its answers."""
    rows = await db.execute(
        select(
            Suggestion.rule_id,
            func.count(case((Suggestion.outcome.in_(suggestions.RIGHT), 1))),
            func.count(case((Suggestion.outcome.in_(suggestions.WRONG), 1))),
        )
        .where(Suggestion.rule_id.in_([rule.id for rule in rules]))
        .group_by(Suggestion.rule_id)
    )
    judged = {rule_id: (right, wrong) for rule_id, right, wrong in rows}
    read = []
    for rule in rules:
        right, wrong = judged.get(rule.id, (0, 0))
        read.append(
            SmartRuleRead.model_validate(rule).model_copy(
                update={"right_count": right, "wrong_count": wrong}
            )
        )
    return read


@router.get("/rules", response_model=list[SmartRuleRead])
async def list_smart_rules(db: AsyncSession = Depends(get_db)) -> list[SmartRuleRead]:
    stmt = (
        select(SmartRule)
        .where(SmartRule.dismissed_at.is_(None))
        .order_by(SmartRule.priority.desc(), SmartRule.hit_count.desc())
    )
    return await _read(db, list((await db.scalars(stmt)).all()))


def file_type(written: str) -> str | None:
    """A file type as rules compare it (".pdf"), or None for anything that is not one type."""
    found = re.fullmatch(r"\*?\.?([a-z0-9_+~-]{1,16})", written.strip().lower())
    return f".{found[1]}" if found else None


async def _checked(
    db: AsyncSession, payload: SmartRuleCreate, new_targets: frozenset[uuid.UUID] = frozenset()
) -> dict[str, Any]:
    """The rule as it is stored, or a refusal in words."""

    def refuse(why: str) -> HTTPException:
        return HTTPException(status_code=422, detail=why)

    values = payload.model_dump()
    for field in ("path_prefix", "filename_glob", "ext", "auto_move_folder"):
        values[field] = (values[field] or "").strip() or None
    if values["ext"]:
        values["ext"] = file_type(values["ext"])
        if values["ext"] is None:
            raise refuse("Give one file type, such as .pdf.")
    values["keyword_any"] = [word.strip() for word in payload.keyword_any if word.strip()]
    if not any(values[f] for f in ("path_prefix", "filename_glob", "ext", "keyword_any")):
        raise refuse("Say which files the rule is for. With nothing filled in it would match none.")
    target = Project if payload.target_type == LinkTargetType.PROJECT else Category
    if payload.target_id not in new_targets and not await db.get(target, payload.target_id):
        raise refuse("That project or category is not there any more.")
    if values["auto_move_folder"]:
        folder = is_allowed_move_folder(values["auto_move_folder"], await allowed_move_roots(db))
        if folder is None:
            raise refuse("The move folder must be inside a watched folder or a project's folder.")
        values["auto_move_folder"] = str(folder)
    return values


@router.post("/rules", response_model=SmartRuleRead, status_code=status.HTTP_201_CREATED)
async def create_smart_rule(
    payload: SmartRuleCreate, db: AsyncSession = Depends(get_db)
) -> SmartRule:
    rule = SmartRule(**await _checked(db, payload))
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


class RuleNote(BaseModel):
    name: str
    reason: str


class RulesExport(BaseModel):
    file: dict
    left_out: list[RuleNote]


class RulesImport(BaseModel):
    content: str = Field(..., max_length=files.MAX_FILE)
    add: bool = False  # first without, to show what the file would add


class RulesImportReport(BaseModel):
    names: list[str] = Field(description="The rules that would be, or were, added.")
    skipped: list[RuleNote]
    added: bool


async def screen_check(
    db: AsyncSession, rule: SmartRule, new_targets: frozenset[uuid.UUID] = frozenset()
) -> None:
    """A rule from a file passes what the new-rule screen passes, and is stored the same way."""
    values = await _checked(
        db,
        SmartRuleCreate(
            name=rule.name,
            priority=rule.priority,
            path_prefix=rule.path_prefix,
            filename_glob=rule.filename_glob,
            ext=rule.ext,
            keyword_any=rule.keyword_any,
            target_type=rule.target_type,
            target_id=rule.target_id,
            auto_move_folder=rule.auto_move_folder,
        ),
        new_targets,
    )
    for field, value in values.items():
        setattr(rule, field, value)


@router.get("/rules/export", response_model=RulesExport)
async def export_smart_rules(db: AsyncSession = Depends(get_db)) -> dict:
    """The rules as a file's content (`modules/rules/files.py`). Nothing is changed."""
    return await files.export_rules(db)


@router.post("/rules/import", response_model=RulesImportReport)
async def import_smart_rules(payload: RulesImport, db: AsyncSession = Depends(get_db)) -> dict:
    """Show what a rules file would add, and add it when asked. Every rule arrives switched off."""
    try:
        rules, skipped = await files.read_rules(db, payload.content, screen_check)
    except files.NotARulesFile as exc:
        raise HTTPException(400, str(exc)) from exc
    names = [rule.name for rule in rules]
    if payload.add:
        db.add_all(rules)
        await db.commit()
    return {"names": names, "skipped": skipped, "added": payload.add}


async def _rule(db: AsyncSession, rule_id: uuid.UUID) -> SmartRule:
    rule = await db.get(SmartRule, rule_id)
    if not rule or rule.dismissed_at is not None:
        raise HTTPException(status_code=404, detail="SmartRule not found.")
    return rule


@router.patch("/rules/{rule_id}/toggle", response_model=SmartRuleRead)
async def toggle_smart_rule(
    rule_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> SmartRuleRead:
    rule = await _rule(db, rule_id)
    if rule.check_pending and not rule.enabled:
        raise HTTPException(
            status_code=409,
            detail="Still checking this rule against your files. Try again in a few minutes.",
        )
    rule.enabled = not rule.enabled
    await db.commit()
    await db.refresh(rule)
    return (await _read(db, [rule]))[0]


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_smart_rule(rule_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    rule = await _rule(db, rule_id)
    if rule.created_from_feedback:  # kept, hidden, so that it is not suggested again
        rule.enabled, rule.dismissed_at = False, datetime.now(UTC)
    else:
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
