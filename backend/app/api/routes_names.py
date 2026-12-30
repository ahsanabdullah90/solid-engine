"""Projects and categories whose names look alike. Reports only; nothing is merged or renamed.

The names stay on this computer: nothing here reaches a cloud AI or the activity log.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import AssetLink, Category, LinkTargetType, Project, ProjectStatus
from app.db.models_system import AppSetting
from app.db.session import get_db
from app.services.similar_names import alike

router = APIRouter(prefix="/api/names", tags=["names"])
DIFFERENT_KEY = "names_not_alike"  # pairs the person said are two different things
SHOWN = 20


class NamedSide(Answer):
    id: uuid.UUID
    name: str
    path: str  # a category with its parents; a project's folder, "" when it has none
    files: int


class SimilarPair(Answer):
    kind: Literal["project", "category"]
    a: NamedSide
    b: NamedSide


class SimilarNames(Answer):
    pairs: list[SimilarPair]
    more: int  # pairs not listed


class Different(BaseModel):
    a: uuid.UUID
    b: uuid.UUID


async def _said_different(db: AsyncSession) -> list[list[str]]:
    return await db.scalar(select(AppSetting.value).where(AppSetting.key == DIFFERENT_KEY)) or []


@router.get("/similar", response_model=SimilarNames)
async def similar_names(db: AsyncSession = Depends(get_db)) -> dict:
    projects = list(
        (
            await db.scalars(
                select(Project)
                .where(Project.status != ProjectStatus.ARCHIVED)
                .order_by(Project.name)
            )
        ).all()
    )
    categories = list((await db.scalars(select(Category).order_by(Category.name))).all())
    by_id = {c.id: c for c in categories}
    groups: list[tuple[str, list]] = [("project", projects)]
    siblings: dict[uuid.UUID | None, list] = {}
    for category in categories:
        siblings.setdefault(category.parent_id, []).append(category)
    groups += [("category", group) for group in siblings.values()]
    known = {tuple(pair) for pair in await _said_different(db)}

    def look() -> list[tuple[str, Project | Category, Project | Category]]:
        return [
            (kind, group[i], group[j])
            for kind, group in groups
            for i, j in alike([item.name for item in group])
            if tuple(sorted((str(group[i].id), str(group[j].id)))) not in known
        ]

    found = await asyncio.to_thread(look)  # the page is not held up by a long list
    shown = found[:SHOWN]
    ids = [item.id for _, a, b in shown for item in (a, b)]
    counted = await db.execute(
        select(AssetLink.target_type, AssetLink.target_id, func.count())
        .where(AssetLink.target_id.in_(ids))
        .group_by(AssetLink.target_type, AssetLink.target_id)
    )
    files = {(kind, target): count for kind, target, count in counted}

    def side(kind: str, item: Project | Category) -> dict:
        if isinstance(item, Project):
            path = item.canonical_folder or ""
        else:
            parents: list[str] = []
            at: Category | None = item
            seen: set[uuid.UUID] = set()
            while at is not None and at.id not in seen:
                seen.add(at.id)
                parents.insert(0, at.name)
                at = by_id.get(at.parent_id) if at.parent_id else None
            path = " / ".join(parents)
        count = files.get((LinkTargetType(kind.upper()), item.id), 0)
        return {"id": item.id, "name": item.name, "path": path, "files": count}

    return {
        "pairs": [{"kind": k, "a": side(k, a), "b": side(k, b)} for k, a, b in shown],
        "more": len(found) - len(shown),
    }


@router.post("/similar/different", status_code=204)
async def these_are_different(payload: Different, db: AsyncSession = Depends(get_db)) -> None:
    """Do not show this pair again. The only thing this feature writes."""
    pair = sorted((str(payload.a), str(payload.b)))
    kept = await _said_different(db)
    if pair not in kept:
        value = [*kept, pair]
        await db.execute(
            insert(AppSetting)
            .values(key=DIFFERENT_KEY, value=value)
            .on_conflict_do_update(index_elements=["key"], set_={"value": value})
        )
        await db.commit()
