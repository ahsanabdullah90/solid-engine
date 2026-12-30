"""Search filters, applied by the database, and the searches the owner keeps."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.db.models import (
    Asset,
    AssetLink,
    Category,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.search import routes
from app.services.search_filters import SearchFilters

needs_db = pytest.mark.skipif(os.environ.get("RUN_DB_TESTS") != "1", reason="needs a database")

NEW_DAY, OLD_DAY = date(2026, 6, 15), date(2024, 1, 10)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute).astimezone()


def test_endings_are_read_however_they_are_written() -> None:
    assert SearchFilters(kind=["PDF", ".docx", " .pdf "]).kind == [".docx", ".pdf"]
    assert SearchFilters(kind=["", "."]).kind is None
    assert SearchFilters().conditions() == []


@pytest.mark.parametrize(
    "wrong",
    [{"folder": "x"}, {"min_bytes": -1}, {"max_bytes": 2**70}, {"changed_to": "9999-12-31"}],
)
def test_a_filter_that_cannot_be_applied_is_refused(wrong: dict) -> None:
    with pytest.raises(ValidationError):
        SearchFilters(**wrong)


@needs_db
async def test_each_filter_keeps_only_its_files() -> None:
    await create_tables_dev()
    async with AsyncSessionLocal() as db:
        mine = WatchedRoot(name="filters", root_path=f"/filters/{uuid.uuid4()}")
        other = WatchedRoot(name="filters 2", root_path=f"/filters/{uuid.uuid4()}")
        db.add_all([mine, other])
        await db.flush()

        def file(root: WatchedRoot, name: str, size: int, changed: datetime) -> Asset:
            return Asset(
                root_id=root.id,
                full_path=f"{root.root_path}/{name}",
                filename=name,
                ext=name[name.rindex(".") :],
                size_bytes=size,
                file_modified_at=changed,
            )

        new = file(mine, "new.pdf", 5_000, _at(NEW_DAY, 23, 59))
        old = file(other, "old.docx", 50, _at(OLD_DAY, 0, 1))
        project = Project(name=f"p-{uuid.uuid4()}", slug=f"p-{uuid.uuid4()}")
        money = Category(name=f"money-{uuid.uuid4()}")
        db.add_all([new, old, project, money])
        await db.flush()
        tax = Category(name="tax", parent_id=money.id)
        db.add(tax)
        await db.flush()
        db.add_all(
            [
                AssetLink(
                    asset_id=new.id, target_type=LinkTargetType.PROJECT, target_id=project.id
                ),
                AssetLink(asset_id=old.id, target_type=LinkTargetType.CATEGORY, target_id=tax.id),
            ]
        )
        await db.flush()

        async def kept(**filters: object) -> set[str]:
            conditions = SearchFilters(**filters).conditions()
            both = Asset.id.in_([new.id, old.id])
            return set(await db.scalars(select(Asset.filename).where(both, *conditions)))

        assert await kept() == {"new.pdf", "old.docx"}
        assert await kept(project_id=project.id) == {"new.pdf"}
        assert await kept(category_id=money.id) == {"old.docx"}  # in a subcategory of it
        assert await kept(category_id=tax.id) == {"old.docx"}
        assert await kept(category_id=project.id) == set()  # a project is no category
        assert await kept(kind=["PDF"]) == {"new.pdf"}
        assert await kept(changed_from=NEW_DAY) == {"new.pdf"}
        assert await kept(changed_to=OLD_DAY) == {"old.docx"}
        assert await kept(changed_from=NEW_DAY, changed_to=NEW_DAY) == {"new.pdf"}
        assert await kept(changed_to=NEW_DAY - timedelta(days=1)) == {"old.docx"}
        assert await kept(folder_id=other.id) == {"old.docx"}
        assert await kept(min_bytes=51) == {"new.pdf"}
        assert await kept(max_bytes=50) == {"old.docx"}
        assert await kept(kind=[".pdf"], folder_id=other.id) == set()
        await db.rollback()
    await engine.dispose()  # each test has its own event loop


@needs_db
async def test_a_search_is_saved_listed_and_deleted() -> None:
    await create_tables_dev()
    name = f"Old bills {uuid.uuid4()}"
    body = routes.SavedSearchWrite(
        name=f"  {name} ", query="electricity bill", filters={"kind": ["pdf"]}
    )
    async with AsyncSessionLocal() as db:
        saved = await routes.save_search(body, db)
        assert (saved.name, saved.filters) == (name, {"kind": [".pdf"]})
    async with AsyncSessionLocal() as db:
        listed = [s for s in await routes.list_saved_searches(db) if s.id == saved.id]
        assert routes.SavedSearchRead.model_validate(listed[0], from_attributes=True).filters.kind
        with pytest.raises(HTTPException) as twice:
            await routes.save_search(body, db)
        assert twice.value.status_code == 409
        assert isinstance(await routes.run_saved_search(saved.id, db), list)
        assert (await routes.delete_saved_search(saved.id, db)).removed
        with pytest.raises(HTTPException) as gone:
            await routes.delete_saved_search(saved.id, db)
        assert gone.value.status_code == 404
    await engine.dispose()
