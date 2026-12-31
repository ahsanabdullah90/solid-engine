"""What a search may be narrowed to. Applied by the database, to every way of finding a file."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import ColumnElement, Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetLink, Category, LinkTargetType

# Sizes and dates outside these are mistakes, and the database cannot compare all of them.
MAX_SIZE = 2**62
# Windows cannot turn a day after the year 3000 into local time.
FIRST_DAY, LAST_DAY = date(1970, 1, 2), date(2999, 12, 30)


def within_limits(saved: dict) -> dict:
    """A saved search from before the limit was lowered still opens: its dates are cut to it."""
    last = LAST_DAY.isoformat()
    return {
        key: last
        if key in ("changed_from", "changed_to") and isinstance(value, str) and value > last
        else value
        for key, value in saved.items()
    }


# The index of meaning picks its nearest rows first and filters them afterwards, so a narrow
# search would come back empty. Up to this many rows are left, every one is compared instead.
# A passage's vector is about 4 KB kept outside its row: 20,000 are about 80 MB to read.
EXACT_UP_TO = 20_000
INDEX_LOOKS_AT = 40  # pgvector's own number of candidates, and so of results
INDEX_LOOKS_AT_MOST = 1000


async def meaning_order(
    db: AsyncSession, distance: ColumnElement[float], narrowed: Select | None, limit: int
) -> ColumnElement[float]:
    """What a meaning search is ordered by. ``narrowed`` selects the rows a filter or a scope
    leaves; None when nothing narrows the search. ``limit`` is how many results are wanted."""
    if narrowed is None:
        await _widen(db, limit)
        return distance.asc()
    some = narrowed.limit(EXACT_UP_TO + 1).subquery()
    if (await db.execute(select(func.count()).select_from(some))).scalar_one() <= EXACT_UP_TO:
        return (distance + 0).asc()  # not the indexed expression: the index is not used
    await _widen(db, INDEX_LOOKS_AT_MOST)
    return distance.asc()


async def _widen(db: AsyncSession, candidates: int) -> None:
    """Let the index of meaning look further. Ends with the transaction."""
    looks_at = min(max(candidates, INDEX_LOOKS_AT), INDEX_LOOKS_AT_MOST)
    await db.execute(select(func.set_config("hnsw.ef_search", str(looks_at), True)))
    # pgvector 0.8 can go on looking until enough rows pass the conditions. Its setting is known
    # once the library is loaded, which making a vector does; an older one has no such setting.
    await db.execute(text("SELECT '[1]'::vector"))
    if await db.scalar(select(func.current_setting("hnsw.iterative_scan", True))) is not None:
        await db.execute(select(func.set_config("hnsw.iterative_scan", "strict_order", True)))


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
