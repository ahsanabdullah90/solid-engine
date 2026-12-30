"""This computer's setup as a file: writing it, and taking from another computer's."""

from __future__ import annotations

import asyncio
import json
from functools import partial

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import LinkTargetType, WatchedRoot
from app.db.session import get_db
from app.modules.rules import files
from app.modules.rules.routes import screen_check
from app.services import settings_file, settings_import
from app.services.runtime_settings import apply_overrides_to_process

router = APIRouter(prefix="/api/settings-file", tags=["settings file"])


class SettingsFileRequest(BaseModel):
    folder: str = Field(min_length=1, max_length=1000)


class SettingsNote(Answer):
    name: str
    reason: str


class SettingsFileWritten(Answer):
    path: str
    left_out: list[SettingsNote]


@router.post("", response_model=SettingsFileWritten)
async def write_settings_file(
    payload: SettingsFileRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Write one new file into the folder. Refused where something uploads or watches it."""
    watched = list((await db.scalars(select(WatchedRoot))).all())
    try:
        folder = await asyncio.to_thread(settings_file.check_place, payload.folder, watched)
        rules = await files.export_rules(db)
        content, left_out = await settings_file.build(db, rules["file"]["rules"])
        path = await asyncio.to_thread(settings_file.write, folder, content)
    except settings_file.CannotWrite as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"path": str(path), "left_out": rules["left_out"] + left_out}


class SettingsContentIn(BaseModel):
    content: str = Field(..., max_length=settings_file.MAX_FILE)


class SettingsTake(SettingsContentIn):
    token: str = Field(..., max_length=64)
    take: list[str] = Field(..., min_length=1, max_length=5000)


class SettingsDetail(Answer):
    what: str
    yours: str
    theirs: str


class SettingsChange(Answer):
    id: str
    section: str
    title: str
    warning: str | None
    needs: list[str]
    details: list[SettingsDetail]


class SettingsPreview(Answer):
    token: str
    changes: list[SettingsChange]
    notes: list[SettingsNote]


class SettingsTaken(Answer):
    taken: int


async def _rule_changes(
    db: AsyncSession, file: settings_import.SettingsContent, plan: settings_import.Plan
) -> None:
    """The file's rules, one change each, read by the rules module as a rules file is."""
    also = {
        (LinkTargetType(kind.upper()), path): new_id
        for (kind, path), (new_id, _) in plan.added.items()
    }
    # Added categories are kept by their lower-case names; rules name them as written.
    for item in file.categories:
        low = tuple(n.strip().lower() for n in item.path)
        if ("category", low) in plan.added:
            written = tuple(n.strip() for n in item.path)
            also[(LinkTargetType.CATEGORY, written)] = plan.added[("category", low)][0]
            if written != low:
                also.pop((LinkTargetType.CATEGORY, low), None)
    needs = {new_id: change for new_id, change in plan.added.values()}
    check = partial(screen_check, new_targets=frozenset(needs))
    seen: set[str] = set()
    for written_rule in file.rules.rules:
        key = json.dumps(["rule", written_rule], sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        one = json.dumps({"solid_engine_rules": files.FORMAT, "rules": [written_rule]})
        rules, skipped = await files.read_rules(db, one, check, also)
        for note in skipped:
            plan.note(f'Rule "{note["name"]}"', note["reason"])
        for rule in rules:
            plan.changes.append(
                settings_import.Change(
                    key,
                    "Rules",
                    f"Add rule {rule.name} (switched off)",
                    "",
                    "off",
                    needs=[needs[rule.target_id]] if rule.target_id in needs else [],
                )
            )


async def _read(
    db: AsyncSession, content: str
) -> tuple[settings_import.SettingsContent, settings_import.Plan]:
    try:
        file = settings_import.parse(content)
    except settings_import.NotASettingsFile as exc:
        raise HTTPException(400, str(exc)) from exc
    plan = await settings_import.plan(db, file)
    await _rule_changes(db, file, plan)
    return file, plan


@router.post("/preview", response_model=SettingsPreview)
async def preview_settings_file(
    payload: SettingsContentIn, db: AsyncSession = Depends(get_db)
) -> dict:
    """What the file would change here. Nothing is changed."""
    _, plan = await _read(db, payload.content)
    return {
        "token": settings_import.token(payload.content, plan.changes),
        "changes": plan.changes,
        "notes": plan.notes,
    }


@router.post("/take", response_model=SettingsTaken)
async def take_from_settings_file(
    payload: SettingsTake, db: AsyncSession = Depends(get_db)
) -> dict:
    """Make the ticked changes, all or none, if the preview still holds."""
    _, plan = await _read(db, payload.content)
    if settings_import.token(payload.content, plan.changes) != payload.token:
        raise HTTPException(
            409, "This is another file, or this computer changed. Look at the preview again."
        )
    by_id = {change.id: change for change in plan.changes}
    take = set(payload.take)
    if not take <= by_id.keys():
        raise HTTPException(400, "A ticked line is not in this file.")
    for change in (by_id[i] for i in take):
        if not set(change.needs) <= take:
            raise HTTPException(400, f'"{change.title}" also needs the line it belongs to.')
    rules = []
    for change in plan.changes:  # in the order they depend on each other; rules last
        if change.id not in take:
            continue
        if change.section == "Rules":
            rules.append(json.loads(change.id)[1])
        else:
            assert change.do is not None
            await change.do()
    await db.flush()
    for written_rule in rules:
        one = json.dumps({"solid_engine_rules": files.FORMAT, "rules": [written_rule]})
        added, skipped = await files.read_rules(db, one, screen_check)
        if skipped:
            await db.rollback()
            raise HTTPException(409, f"{skipped[0]['reason']} Nothing was changed.")
        db.add_all(added)
        await db.flush()
    await db.commit()
    await apply_overrides_to_process(db)
    return {"taken": len(take)}
