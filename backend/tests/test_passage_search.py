"""The one search over passages: ranking, reasons, scope and files with no passages."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    Base,
    LinkTargetType,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.db.words import passage_parts, question_words
from app.services.passage_search import find_files, find_passages

_DB_NAME = make_url(settings.database_url).database or ""
needs_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

MODEL = "test-model"


def _vector(first: float) -> list[float]:
    return [first, 1.0 - first] + [0.0] * 1022


def test_question_words_are_cut_like_the_database_cuts_them() -> None:
    assert question_words("When does my car_insurance.pdf end?") == [
        "car",
        "insurance",
        "pdf",
        "end",
    ]
    assert question_words("۱۲۳۴۵ كتاب") == ["12345", "\u06a9تاب"]  # noqa: RUF001
    assert question_words("what is the") == ["what", "is", "the"]  # nothing else to look for
    assert question_words("?!") == []
    assert question_words("car ka bima kab khatam hoga") == ["car", "bima", "khatam"]
    rent, due = "\u06a9\u0631\u0627\u06cc\u06c1", "\u062f\u06cc\u0646\u0627"
    assert question_words(f"{rent} \u06a9\u0628 {due} \u06c1\u06d2") == [rent, due]


def test_the_words_are_marked_in_the_passage_as_it_is_written() -> None:
    text = "Policy no. 12345-678 for the Car_Insurance: كتاب ۱۲ renewals."
    words = question_words("car insurance renewal کتاب 12")
    parts = passage_parts(text, words)
    assert "".join(part for part, _ in parts) == text
    assert [part for part, marked in parts if marked] == [
        "Car",
        "Insurance",
        "كتاب",
        "۱۲",
        "renewals",
    ]


def test_a_long_passage_is_cut_around_the_first_word() -> None:
    text = "filler " * 200 + "zanzibar clause " + "tail " * 200
    parts = passage_parts(text, ["zanzibar"], max_chars=200)
    shown = "".join(part for part, _ in parts)
    assert shown.startswith("... ") and shown.endswith(" ...") and len(shown) <= 210
    assert ("zanzibar", True) in parts


@pytest.fixture
async def root() -> AsyncIterator[uuid.UUID]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    async with AsyncSessionLocal() as db:
        folder = WatchedRoot(name="docs", root_path="/srv/docs")
        db.add(folder)
        await db.commit()
        root_id = folder.id
    yield root_id
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _add(
    root_id: uuid.UUID,
    name: str,
    *passages: str,
    age_days: int = 0,
    vector: list[float] | None = None,
) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        asset = Asset(
            root_id=root_id,
            full_path=f"/srv/docs/{name}",
            filename=name,
            ext=".txt",
            size_bytes=1,
            status=AssetStatus.INDEXED,
            updated_at=datetime.now(UTC) - timedelta(days=age_days),
            embedding=vector if not passages else None,
            embedding_model=MODEL if vector and not passages else None,
        )
        db.add(asset)
        await db.flush()
        for number, content in enumerate(passages):
            db.add(
                AssetChunk(
                    asset_id=asset.id,
                    chunk_index=number,
                    page_number=number + 1,
                    content=content,
                    embedding=vector,
                    embedding_model=MODEL if vector else None,
                )
            )
        await db.commit()
        return asset.id


@needs_db
async def test_an_old_best_match_beats_200_newer_weak_ones(root: uuid.UUID) -> None:
    best = await _add(root, "old.txt", "The car insurance ends on 3 May.", age_days=900)
    for number in range(200):
        await _add(root, f"new{number}.txt", "A car was seen.")
    async with AsyncSessionLocal() as db:
        files = await find_files(db, "car insurance ends", limit=5)
        passages = await find_passages(db, "car insurance ends", limit=3)
    assert files[0].asset.id == best
    assert passages[0].asset.id == best


@needs_db
async def test_a_word_in_the_tenth_passage_is_found_with_its_page(root: uuid.UUID) -> None:
    filler = ["Nothing of note here."] * 9
    wanted = await _add(root, "long.txt", *filler, "The zanzibar clause is here.")
    async with AsyncSessionLocal() as db:
        hit = (await find_files(db, "zanzibar", limit=5))[0]
    assert hit.asset.id == wanted and hit.chunk is not None
    assert hit.chunk.page_number == 10 and hit.reasons == ("words",)


@needs_db
async def test_each_file_is_listed_once_and_says_why(root: uuid.UUID) -> None:
    both = await _add(root, "zanzibar.txt", "About zanzibar.", "More zanzibar.")
    picture = await _add(root, "zanzibar beach.jpg")  # no passages: found by its name
    near = await _add(root, "other.txt", "Spice island.", vector=_vector(1.0))
    async with AsyncSessionLocal() as db:
        hits = await find_files(db, "zanzibar", vector=_vector(1.0), model=MODEL, limit=10)
    reasons = {hit.asset.id: hit.reasons for hit in hits}
    assert len(hits) == 3
    assert reasons == {both: ("words", "name"), picture: ("name",), near: ("meaning",)}
    assert next(h for h in hits if h.asset.id == picture).chunk is None
    assert next(h for h in hits if h.asset.id == near).chunk is not None


@needs_db
async def test_a_scope_keeps_only_its_files(root: uuid.UUID) -> None:
    inside = await _add(root, "in.txt", "zanzibar")
    await _add(root, "out.txt", "zanzibar", vector=_vector(1.0))
    project = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(AssetLink(asset_id=inside, target_type=LinkTargetType.PROJECT, target_id=project))
        await db.commit()
        scope = (LinkTargetType.PROJECT, project)
        for found in (
            await find_files(db, "zanzibar", vector=_vector(1.0), model=MODEL, scope=scope),
            await find_passages(db, "zanzibar", vector=_vector(1.0), model=MODEL, scope=scope),
        ):
            assert [hit.asset.id for hit in found] == [inside]
