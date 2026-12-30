"""What a search may be narrowed to. Applied by the database, to every way of finding a file."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetLink, Category, LinkTargetType

# Sizes and dates outside these are mistakes, and the database cannot compare all of them.
MAX_SIZE = 2**62
FIRST_DAY, LAST_DAY = date(1970, 1, 2), date(9999, 1, 1)


# The index of meaning picks its nearest rows first and filters them afterwards, so a narrow
# search would come back empty. Up to this many rows are left, every one is compared instead.
EXACT_UP_TO = 100_000
WIDEST_INDEX_SEARCH = "1000"  # pgvector's most


async def meaning_order(
    db: AsyncSession, distance: ColumnElement[float], narrowed: Select | None
) -> ColumnElement[float]:
    """What a meaning search is ordered by. ``narrowed`` selects the rows a filter or a scope
    leaves; None when nothing narrows the search."""
    if narrowed is None:
        return distance.asc()
    some = narrowed.limit(EXACT_UP_TO + 1).subquery()
    if await db.scalar(select(func.count()).select_from(some)) <= EXACT_UP_TO:
        return (distance + 0).asc()  # not the indexed expression: the index is not used
    # Very many rows left: the index, looking as far as it can. Ends with the transaction.
    await db.execute(select(func.set_config("hnsw.ef_search", WIDEST_INDEX_SEARCH, True)))
    return distance.asc()


class SearchFilters(BaseModel):
    """Every part is optional; the parts given all have to hold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None  # its subcategories too
    kind: list[str] | None = Field(default=None, max_length=50)  # file name endings, ".pdf"
    changed_from: date | None = Field(default=None, ge=FIRST_DAY, le=LAST_DAY)  # by the
    changed_to: date | None = Field(default=None, ge=FIRST_DAY, le=LAST_DAY)  # file's own date
    folder_id: uuid.UUID | None = None  # a watched folder
    min_bytes: int | None = Field(default=None, ge=0, le=MAX_SIZE)
    max_bytes: int | None = Field(default=None, ge=0, le=MAX_SIZE)

    @field_validator("kind")
    @classmethod
    def _endings(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        endings = {f".{v.strip().lstrip('.').lower()}" for v in value if v.strip().lstrip(".")}
        return sorted(endings) or None

    def conditions(self) -> list[ColumnElement[bool]]:
        """Conditions on ``Asset``. Empty when nothing is narrowed."""
        found: list[ColumnElement[bool]] = []
        if self.project_id:
            found.append(_linked(LinkTargetType.PROJECT, AssetLink.target_id == self.project_id))
        if self.category_id:
            tree = select(Category.id).where(Category.id == self.category_id).cte(recursive=True)
            tree = tree.union(select(Category.id).join(tree, Category.parent_id == tree.c.id))
            found.append(
                _linked(LinkTargetType.CATEGORY, AssetLink.target_id.in_(select(tree.c.id)))
            )
        if self.kind:
            found.append(Asset.ext.in_(self.kind))
        # A date is a day on this computer's clock; the last day counts as a whole.
        if self.changed_from:
            found.append(Asset.file_modified_at >= _start_of(self.changed_from))
        if self.changed_to:
            found.append(Asset.file_modified_at < _start_of(self.changed_to + timedelta(days=1)))
        if self.folder_id:
            found.append(Asset.root_id == self.folder_id)
        if self.min_bytes is not None:
            found.append(Asset.size_bytes >= self.min_bytes)
        if self.max_bytes is not None:
            found.append(Asset.size_bytes <= self.max_bytes)
        return found


def _linked(kind: LinkTargetType, which: ColumnElement[bool]) -> ColumnElement[bool]:
    return (
        select(AssetLink.id)
        .where(AssetLink.asset_id == Asset.id, AssetLink.target_type == kind, which)
        .exists()
    )


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time.min).astimezone()
