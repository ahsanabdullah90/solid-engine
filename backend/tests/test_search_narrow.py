"""Meaning search: narrowed to a few files, and with one very long file among short ones."""

from __future__ import annotations

import os
import random
import uuid

import pytest
from sqlalchemy import text

from app.db.models import Asset, AssetChunk, AssetLink, LinkTargetType, Project, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import passage_search, search_filters
from app.services.search_filters import SearchFilters

pytestmark = pytest.mark.skipif(os.environ.get("RUN_DB_TESTS") != "1", reason="needs a database")


# Two directions of each test's own: other vectors are then far from these, also those the index
# still holds of rows that were rolled back.
_DIRECTIONS = [0, 1]


@pytest.fixture(autouse=True)
def _own_directions() -> None:
    _DIRECTIONS[:] = random.sample(range(1024), 2)


def _vector(first: float, second: float) -> list[float]:
    vector = [0.0] * 1024
    vector[_DIRECTIONS[0]], vector[_DIRECTIONS[1]] = first, second
    return vector


async def _as_a_large_library(db) -> None:
    """The database takes its meaning index whenever it can."""
    for plan in ("seqscan", "bitmapscan", "sort"):
        await db.execute(text(f"SET LOCAL enable_{plan} = off"))


def _passage(asset: Asset, index: int, vector: list[float], model: str) -> AssetChunk:
    return AssetChunk(
        asset_id=asset.id,
        chunk_index=index,
        content="x",
        embedding=vector,
        embedding_model=model,
    )


@pytest.mark.parametrize("passages", [True, False])
@pytest.mark.parametrize("by", ["filter", "scope"])
async def test_one_file_behind_300_nearer_ones_is_found(passages: bool, by: str) -> None:
    await create_tables_dev()
    model = f"made-up-{uuid.uuid4().hex[:8]}"  # other tests' vectors are not compared
    async with AsyncSessionLocal() as db:
        many = WatchedRoot(name="many", root_path=f"/narrow/{uuid.uuid4()}")
        one = WatchedRoot(name="one", root_path=f"/narrow/{uuid.uuid4()}")
        project = Project(name=f"n-{uuid.uuid4()}", slug=f"n-{uuid.uuid4()}")
        db.add_all([many, one, project])
        await db.flush()

        def file(root: WatchedRoot, name: str, vector: list[float]) -> Asset:
            path = f"{root.root_path}/{name}"
            return Asset(
                root_id=root.id,
                full_path=path,
                filename=name,
                ext=".txt",
                embedding=vector,
                embedding_model=model,
            )

        near = [(file(many, f"{i}.txt", _vector(1, i / 10_000)), i / 10_000) for i in range(300)]
        inside = file(one, "inside.txt", _vector(0, 1))
        db.add_all([asset for asset, _ in near] + [inside])
        await db.flush()
        db.add(
            AssetLink(asset_id=inside.id, target_type=LinkTargetType.PROJECT, target_id=project.id)
        )
        if passages:
            db.add_all([_passage(asset, 0, _vector(1, off), model) for asset, off in near])
            db.add(_passage(inside, 0, _vector(0, 1), model))
        await db.flush()
        await _as_a_large_library(db)

        narrow: dict = (
            {"filters": SearchFilters(folder_id=one.id)}
            if by == "filter"
            else {"scope": (LinkTargetType.PROJECT, project.id)}
        )
        found = await passage_search.find_files(
            db, "qqq", vector=_vector(1, 0), model=model, limit=5, **narrow
        )

        assert [(hit.asset.filename, hit.reasons) for hit in found] == [
            ("inside.txt", ("meaning",))
        ]
        await db.rollback()
    await engine.dispose()  # each test has its own event loop


async def _long_and_short(db, model: str, off: float, *, file_vectors: bool = True) -> None:
    """One file with 300 near passages, ten with one passage each, ``off`` further away."""
    root = WatchedRoot(name="long", root_path=f"/long/{uuid.uuid4()}")
    db.add(root)
    await db.flush()
    names = ["long.txt"] + [f"short{i}.txt" for i in range(10)]
    files = [
        Asset(
            root_id=root.id,
            full_path=f"{root.root_path}/{name}",
            filename=name,
            ext=".txt",
            embedding=_vector(1, 0 if name == "long.txt" else off) if file_vectors else None,
            embedding_model=model if file_vectors else None,
        )
        for name in names
    ]
    db.add_all(files)
    await db.flush()
    db.add_all([_passage(files[0], i, _vector(1, i / 10_000), model) for i in range(300)])
    db.add_all([_passage(asset, 0, _vector(1, off), model) for asset in files[1:]])
    await db.flush()
    # Every passage compared: these are about which files are taken. A few made-up vectors are
    # no test of the index, and one crowded with rolled-back rows answers by chance.
    await db.execute(text("SET LOCAL enable_indexscan = off"))


async def test_without_a_filter_the_index_looks_as_far_as_is_asked_for() -> None:
    await create_tables_dev()
    async with AsyncSessionLocal() as db:
        distance = Asset.embedding.cosine_distance(_vector(1, 0))
        for asked, looks_at in ((160, "160"), (5, "40"), (5000, "1000")):
            await search_filters.meaning_order(db, distance, None, asked)
            assert await db.scalar(text("SHOW hnsw.ef_search")) == looks_at
        await db.rollback()
    await engine.dispose()


@pytest.mark.parametrize("file_vectors", [True, False])
async def test_one_very_long_file_does_not_hide_the_others(file_vectors: bool) -> None:
    await create_tables_dev()
    model = f"made-up-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        # Without file vectors the passages alone have to bring the other files.
        await _long_and_short(db, model, 0.2, file_vectors=file_vectors)

        files = await passage_search.find_files(db, "qqq", vector=_vector(1, 0), model=model)
        chat = await passage_search.find_passages(db, "qqq", vector=_vector(1, 0), model=model)

        assert len(files) == 11 and all(hit.chunk is not None for hit in files)
        assert len(chat) == 6 and len({p.asset.filename for p in chat}) >= 3
        assert [p.asset.filename for p in chat].count("long.txt") == 3
        await db.rollback()
    await engine.dispose()


async def test_the_only_close_file_may_fill_every_place() -> None:
    await create_tables_dev()
    model = f"made-up-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        await _long_and_short(db, model, 2.0)  # the others are about something else

        chat = await passage_search.find_passages(db, "qqq", vector=_vector(1, 0), model=model)

        assert [p.asset.filename for p in chat] == ["long.txt"] * 6
        await db.rollback()
    await engine.dispose()


async def test_with_very_many_rows_left_the_index_is_still_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_filters, "EXACT_UP_TO", 2)
    await create_tables_dev()
    model = f"made-up-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        await _long_and_short(db, model, 0.2)

        await passage_search.find_passages(
            db, "qqq", vector=_vector(1, 0), model=model, filters=SearchFilters(kind=["txt"])
        )

        assert await db.scalar(text("SHOW hnsw.ef_search")) == "1000"
        await db.rollback()
    await engine.dispose()


async def test_the_index_goes_on_looking_where_pgvector_can() -> None:
    """pgvector 0.8 (the app's is 0.8.7): the setting is really on. Older ones have no such one."""
    await create_tables_dev()
    async with AsyncSessionLocal() as db:
        await search_filters.meaning_order(
            db, Asset.embedding.cosine_distance(_vector(1, 0)), None, 5
        )
        value = await db.scalar(text("SELECT current_setting('hnsw.iterative_scan', true)"))
        await db.rollback()
    await engine.dispose()
    if value is None:
        pytest.skip("this database's pgvector is older than 0.8")
    assert value == "strict_order"
