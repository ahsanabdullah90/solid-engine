"""Words the database must find: Urdu, numbers with dashes, parts of file names."""

from __future__ import annotations

import importlib.util
import os
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.db import words
from app.db.models import Asset, AssetChunk, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine

needs_db = pytest.mark.skipif(os.environ.get("RUN_DB_TESTS") != "1", reason="needs a database")


def _migration() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0022_passage_words.py"
    spec = importlib.util.spec_from_file_location("passage_words", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_the_migration_holds_the_same_functions() -> None:
    migration = _migration()

    assert migration.WORDS_FUNCTION == words.WORDS_FUNCTION
    assert migration.QUERY_FUNCTION == words.QUERY_FUNCTION


class _Database:
    """Answers the migration's three questions in order."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)

    def execute(self, _: object) -> SimpleNamespace:
        answer = self.answers.pop(0)
        return SimpleNamespace(one=lambda: answer, scalar=lambda: answer)


def test_an_update_that_cannot_fit_is_not_started(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check = _migration()._check_room

    with pytest.raises(words.NotEnoughRoom, match="Nothing was changed"):
        check(_Database((True, 10**18), True, str(tmp_path)))
    assert "takes longer" in capsys.readouterr().out

    check(_Database((False, 1000), True, str(tmp_path)))
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("answers", [[False], [True, "/no/such/folder/here"]])
def test_a_database_whose_drive_cannot_be_seen_is_updated(answers: list[object]) -> None:
    _migration()._check_room(_Database((False, 10**18), *answers))


async def _found(question: str, content: str, *, filename: str = "a.txt") -> tuple[bool, bool]:
    """(found in the passage, found in the file name) for one question."""
    await create_tables_dev()
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="words", root_path=f"/words/{uuid.uuid4()}")
        db.add(root)
        await db.flush()
        asset = Asset(root_id=root.id, full_path=f"{root.root_path}/{filename}", filename=filename)
        db.add(asset)
        await db.flush()
        db.add(AssetChunk(asset_id=asset.id, chunk_index=0, content=content))
        await db.flush()
        query = func.se_search_query(question)
        in_passage = await db.scalar(
            select(func.count())
            .select_from(AssetChunk)
            .where(AssetChunk.asset_id == asset.id, AssetChunk.words.op("@@")(query))
        )
        in_name = await db.scalar(
            select(func.count())
            .select_from(Asset)
            .where(Asset.id == asset.id, Asset.name_words.op("@@")(query))
        )
        await db.rollback()
    await engine.dispose()  # each test has its own event loop
    return bool(in_passage), bool(in_name)


@needs_db
@pytest.mark.parametrize(
    ("question", "content"),
    [
        ("بجلی", "مارچ کا بجلی کا بل ادا ہو گیا۔"),  # noqa: RUF001
        ("کرایہ", "مكان كا کرايہ"),  # written with the Arabic kaf and yeh
        ("کتاب", "کِتَاب"),  # vowel signs
        ("12345-1234567-1", "CNIC: 12345-1234567-1"),
        ("1234567", "CNIC: 12345-1234567-1"),
        ("2024", "رسید ۲۰۲۴"),
        ("insur", "Your insurance ends in May."),
        ("Müller", "Invoice for Müller."),
    ],
)
async def test_a_word_is_found_in_a_passage(question: str, content: str) -> None:
    assert (await _found(question, content))[0]


@needs_db
@pytest.mark.parametrize("question", ["insurance", "insur", "2024", "car insurance?"])
async def test_part_of_a_file_name_is_found(question: str) -> None:
    assert (await _found(question, "nothing", filename="car_insurance-2024.pdf"))[1]


@needs_db
@pytest.mark.parametrize("question", ["گیس", "?!  -", "", "' | & ! ( ) : * \\"])
async def test_what_is_not_there_or_is_no_word_finds_nothing(question: str) -> None:
    assert await _found(question, "مارچ کا بجلی کا بل") == (False, False)
