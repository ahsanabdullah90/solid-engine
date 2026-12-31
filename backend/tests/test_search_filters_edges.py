"""Edge cases of the search filters and of reading dates."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime

import pytest
from fresh_database import empty_tables
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, WatchedRoot
from app.db.session import AsyncSessionLocal, engine
from app.services import search_filters
from app.services.dates import URDU_MONTHS, make_date, month_number, parse_date_string
from app.services.search_filters import SearchFilters

needs_db = pytest.mark.skipif(os.environ.get("RUN_DB_TESTS") != "1", reason="needs a database")

URDU_WORD = "\u0627\u0631\u062f\u0648"
URDU_DECEMBER = "\u062f\u0633\u0645\u0628\u0631"


def test_the_urdu_months_stand_in_calendar_order() -> None:
    assert len(set(URDU_MONTHS)) == len(URDU_MONTHS) == 12
    assert URDU_MONTHS[0] == "\u062c\u0646\u0648\u0631\u06cc"
    assert URDU_MONTHS[4] == "\u0645\u0626\u06cc"
    assert URDU_MONTHS[11] == URDU_DECEMBER


def test_urdu_month_names_are_left_to_the_caller() -> None:
    assert month_number(URDU_DECEMBER) is None
    assert parse_date_string(f"31 {URDU_DECEMBER} 2026") is None
    assert parse_date_string(URDU_WORD) is None


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("\u06f3\u06f1/\u06f1\u06f2/\u06f2\u06f0\u06f2\u06f6", date(2026, 12, 31)),
        ("\u06f2\u06f0\u06f2\u06f7-\u06f0\u06f1-\u06f0\u06f1", date(2027, 1, 1)),
    ],
)
def test_a_date_in_urdu_figures_is_read(written: str, expected: date) -> None:
    assert parse_date_string(written) == expected


def test_an_urdu_file_ending_is_kept_as_written() -> None:
    assert SearchFilters(kind=[URDU_WORD]).kind == [f".{URDU_WORD}"]


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("31/12/2026", date(2026, 12, 31)),
        ("1/1/2027", date(2027, 1, 1)),
        ("12/31/2026", date(2026, 12, 31)),
        ("December 31st, 2026", date(2026, 12, 31)),
        ("1st of January 2027", date(2027, 1, 1)),
        ("12/2026", date(2026, 12, 31)),
        ("Jan 2027", date(2027, 1, 31)),
        ("31/12/99", date(2099, 12, 31)),  # every two-digit year is of this century
        ("1/1/00", date(2000, 1, 1)),
        (" 31/12/2026. ", date(2026, 12, 31)),
    ],
)
def test_dates_at_the_turn_of_a_year(written: str, expected: date) -> None:
    assert parse_date_string(written) == expected


@pytest.mark.parametrize(
    "written",
    ["32/12/2026", "31/13/2026", "0/1/2027", "29/02/2027", "13/2026", "31/12/20261"],
)
def test_a_day_that_does_not_exist_is_not_a_date(written: str) -> None:
    assert parse_date_string(written) is None


def test_the_last_day_of_a_month_without_a_day() -> None:
    assert make_date(2026, 12, None) == date(2026, 12, 31)
    assert make_date(2028, 2, None) == date(2028, 2, 29)
    assert make_date(2026, 0, None) is None
    assert make_date(2026, 13, None) is None
    assert make_date(10_000, 1, 1) is None


@pytest.mark.parametrize("written", ["", "   ", " ,. ", "\n\t"])
def test_nothing_written_is_no_date(written: str) -> None:
    assert parse_date_string(written) is None


@pytest.mark.parametrize("word", ["", ".", "ja", "ju", "de%", "d_c", "december" + "r" * 10_000])
def test_a_word_that_names_no_month(word: str) -> None:
    assert month_number(word) is None


@pytest.mark.parametrize(
    "written",
    [
        "31_12_2026",
        "31%12%2026",
        "%31/12/2026",
        "31 Dec_ 2026",
        "1" * 10_000,
        "31 " + "a" * 10_000 + " 2026",
    ],
)
def test_odd_or_very_long_text_is_no_date(written: str) -> None:
    assert parse_date_string(written) is None


def test_very_much_space_inside_a_date_does_not_matter() -> None:
    written = "31" + " " * 10_000 + "December" + "\n" * 10_000 + "2026"
    assert parse_date_string(written) == date(2026, 12, 31)


@pytest.mark.parametrize("kind", [[], [""], ["  ", ".", "...", " . "]])
def test_empty_endings_narrow_nothing(kind: list[str]) -> None:
    filters = SearchFilters(kind=kind)
    assert filters.kind is None
    assert filters.conditions() == []


@pytest.mark.parametrize(
    "field",
    ["project_id", "category_id", "kind", "changed_from", "changed_to", "folder_id", "min_bytes"],
)
def test_empty_text_is_refused(field: str) -> None:
    with pytest.raises(ValidationError):
        SearchFilters.model_validate({field: ""})


def test_a_size_of_nothing_still_narrows() -> None:
    assert len(SearchFilters(min_bytes=0, max_bytes=0).conditions()) == 2


def test_percent_and_underscore_stay_in_an_ending() -> None:
    assert SearchFilters(kind=["a_b", "50%", "%", "_"]).kind == [".%", ".50%", "._", ".a_b"]


def test_very_long_values() -> None:
    assert SearchFilters(kind=["x" * 10_000]).kind == ["." + "x" * 10_000]
    assert len(SearchFilters(kind=[f"e{i}" for i in range(50)]).kind or []) == 50
    with pytest.raises(ValidationError):
        SearchFilters(kind=["pdf"] * 51)
    with pytest.raises(ValidationError):
        SearchFilters.model_validate({"changed_from": "2" * 10_000})


@pytest.mark.parametrize(
    "wrong",
    [
        {"changed_from": date(1970, 1, 1)},
        {"changed_to": date(2999, 12, 31)},
        {"min_bytes": 2**62 + 1},
        {"max_bytes": -1},
    ],
)
def test_one_step_past_a_limit_is_refused(wrong: dict) -> None:
    with pytest.raises(ValidationError):
        SearchFilters(**wrong)


def test_the_largest_size_is_accepted() -> None:
    assert len(SearchFilters(min_bytes=2**62, max_bytes=2**62).conditions()) == 2


@pytest.mark.parametrize("field", ["changed_from", "changed_to"])
@pytest.mark.parametrize("day", [date(1970, 1, 2), date(2999, 12, 30)])
def test_every_accepted_day_can_be_searched_for(field: str, day: date) -> None:
    assert len(SearchFilters.model_validate({field: day}).conditions()) == 1


def test_a_day_starts_at_midnight_on_this_computers_clock() -> None:
    start = search_filters._start_of(date(2027, 1, 1))
    assert start == datetime(2027, 1, 1, 0, 0).astimezone()
    assert start.utcoffset() is not None


def test_a_range_that_ends_before_it_starts_is_not_turned_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[date] = []

    def start_of(day: date) -> datetime:
        asked.append(day)
        return datetime(2000, 1, 1).astimezone()

    monkeypatch.setattr(search_filters, "_start_of", start_of)
    SearchFilters(changed_from=date(2027, 1, 1), changed_to=date(2026, 12, 31)).conditions()

    # From the start of the first day, to before the start of the day after the last one.
    assert asked == [date(2027, 1, 1), date(2027, 1, 1)]


@pytest.fixture
async def tables() -> AsyncIterator[None]:
    # Connections an earlier test left in the pool belong to its event loop, which is closed.
    await engine.dispose(close=False)
    await empty_tables()
    yield
    await engine.dispose()


async def _root(db: AsyncSession) -> WatchedRoot:
    root = WatchedRoot(name="edges", root_path=f"/edges/{uuid.uuid4()}")
    db.add(root)
    await db.flush()
    return root


def _file(root: WatchedRoot, name: str, size: int = 1, changed: datetime | None = None) -> Asset:
    return Asset(
        root_id=root.id,
        full_path=f"{root.root_path}/{name}",
        filename=name,
        ext=name[name.rindex(".") :],
        size_bytes=size,
        file_modified_at=changed,
    )


async def _kept(db: AsyncSession, files: list[Asset], filters: SearchFilters) -> set[str]:
    among = Asset.id.in_([file.id for file in files])
    return set(await db.scalars(select(Asset.filename).where(among, *filters.conditions())))


@needs_db
async def test_files_either_side_of_new_year_are_told_apart(tables: None) -> None:
    async with AsyncSessionLocal() as db:
        root = await _root(db)
        last = datetime(2026, 12, 31, 23, 59, 59, 999_999).astimezone()
        first = datetime(2027, 1, 1, 0, 0).astimezone()
        files = [
            _file(root, "last.txt", changed=last),
            _file(root, "first.txt", changed=first),
            _file(root, "undated.txt"),
        ]
        db.add_all(files)
        await db.flush()
        eve, new_year = date(2026, 12, 31), date(2027, 1, 1)

        assert await _kept(db, files, SearchFilters(changed_to=eve)) == {"last.txt"}
        assert await _kept(db, files, SearchFilters(changed_from=new_year)) == {"first.txt"}
        both = SearchFilters(changed_from=eve, changed_to=new_year)
        assert await _kept(db, files, both) == {"last.txt", "first.txt"}
        backwards = SearchFilters(changed_from=new_year, changed_to=eve)
        assert await _kept(db, files, backwards) == set()
        await db.rollback()


@needs_db
async def test_percent_and_underscore_are_no_wildcards(tables: None) -> None:
    async with AsyncSessionLocal() as db:
        root = await _root(db)
        files = [
            _file(root, "percent.p%"),
            _file(root, "plain.pdf"),
            _file(root, "under.a_b"),
            _file(root, "letter.axb"),
            _file(root, f"urdu.{URDU_WORD}"),
            _file(root, "empty.txt", size=0),
        ]
        db.add_all(files)
        await db.flush()

        assert await _kept(db, files, SearchFilters(kind=["p%"])) == {"percent.p%"}
        assert await _kept(db, files, SearchFilters(kind=["a_b"])) == {"under.a_b"}
        assert await _kept(db, files, SearchFilters(kind=["%"])) == set()
        assert await _kept(db, files, SearchFilters(kind=["___"])) == set()
        assert await _kept(db, files, SearchFilters(kind=["x" * 10_000])) == set()
        assert await _kept(db, files, SearchFilters(kind=[URDU_WORD])) == {f"urdu.{URDU_WORD}"}
        assert await _kept(db, files, SearchFilters(max_bytes=0)) == {"empty.txt"}
        assert await _kept(db, files, SearchFilters(min_bytes=2, max_bytes=1)) == set()
        await db.rollback()


def test_a_saved_search_with_a_later_date_still_opens() -> None:
    saved = search_filters.within_limits({"changed_to": "9999-01-01", "changed_from": "2027-01-01"})
    assert SearchFilters.model_validate(saved).changed_to == date(2999, 12, 30)
    assert saved["changed_from"] == "2027-01-01"
