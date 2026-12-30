"""The baseline report holds counts and types, never anything that names a person's files."""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.baseline.__main__ import main, take_report
from tools.baseline.core import FileRow, Rows, build, compare, render

from app.config import settings
from app.db.models import (
    ActivityEvent,
    Asset,
    Base,
    DuplicateGroup,
    DuplicateMatchType,
    DuplicateMember,
    WatchedRoot,
)
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import AsyncSessionLocal, create_tables_dev, engine

# Planted wherever a careless report could pick it up.
SECRET = "Zarqa-Salary-4111111111111111"
_DB_NAME = make_url(settings.database_url).database or ""


def _report(rows: Rows) -> dict:
    return build(
        rows,
        reasons={"password"},
        states={"ACTIVE"},
        match_kinds={"EXACT"},
        group_states={"OPEN"},
        version="1.0.0",
        computer="PC",
        taken_at="2026-12-30T00:00:00+05:00",
    )


def test_no_value_from_a_row_reaches_the_report() -> None:
    word = "ZarqaSalary"  # one word, the hardest to tell from a code
    poisoned = Rows(
        files=[FileRow(f".{word}", 5, word, None, None, None, (word,), False, word)],
        incidents=[(word, 2)],
        jobs=[(word, word, 3, word, word)],
        duplicates=[(word, word, 2)],
    )
    report = _report(poisoned)
    out = json.dumps(report) + render(report)
    assert word.lower() not in out.lower()
    assert report["files"]["by_type"] == {"other": {"files": 1, "bytes": 5}}


def test_counts_times_and_comparison() -> None:
    rows = Rows(
        files=[
            FileRow(".pdf", 10, "ACTIVE", False, True, True),
            FileRow(
                ".PDF", 30, "ACTIVE", None, False, False, ("password",), True, "not read in full"
            ),
        ],
        jobs=[
            ("extract_text_job", "done", 100, "a", None),
            ("extract_text_job", "failed", 300, "b", "TimeoutError"),
            ("embed_job", "done", 50, "a", None),
        ],
    )
    first = _report(rows)
    assert first["files"]["by_type"] == {"pdf": {"files": 2, "bytes": 40}}
    assert first["files"]["reading"]["read_in_full"] == 1
    assert first["files"]["cloud"]["held_back"] == {"not read in full": 1}
    assert first["time"]["per_file"]["slowest_ms"] == 300
    assert first["time"]["per_step"]["extract_text_job"]["failed"] == 1
    assert first["errors"]["failed_jobs_by_error"] == {"TimeoutError": 1}
    rows.files.pop()
    changed = compare(first, _report(rows))
    assert "| files.total.files | 2 | 1 | -1 |" in changed
    assert "| files.cloud.held_back.not read in full | 1 | 0 | -1 |" in changed


def test_an_unreadable_report_is_not_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    assert main(["--compare", str(tmp_path / "none.json"), str(tmp_path / "none.json")]) == 2
    assert "could not be read" in capsys.readouterr().err


@pytest.fixture
async def empty_database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)
async def test_a_private_looking_database_gives_a_clean_report(
    empty_database: None, tmp_path: Path
) -> None:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name=SECRET, root_path=f"/{SECRET}", local_only=True)
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=f"/{SECRET}/{SECRET}.pdf",
            filename=f"{SECRET}.pdf",
            ext=".pdf",
            size_bytes=7,
            summary=SECRET,
            extracted_text_preview=f"insurance {SECRET}",
            tags=[SECRET],
        )
        db.add(asset)
        await db.flush()
        group = DuplicateGroup(match_type=DuplicateMatchType.EXACT, diff_summary=SECRET)
        db.add(group)
        await db.flush()
        db.add(DuplicateMember(group_id=group.id, asset_id=asset.id))
        db.add(
            SystemIncident(
                service="worker",
                severity=IncidentSeverity.ERROR,
                error_code="ROOT_UNSAFE_PAUSED",
                message=SECRET,
                traceback=SECRET,
                context={"path": SECRET},
            )
        )
        db.add(
            ActivityEvent(
                actor="app",
                action="job extract_text_job",
                name="extract_text_job",
                target_kind="asset",
                target_id=str(uuid.uuid4()),
                result="done",
                duration_ms=12,
            )
        )
        await db.commit()

    path = await take_report(tmp_path)

    out = path.read_text(encoding="utf-8") + path.with_suffix(".md").read_text(encoding="utf-8")
    for part in (SECRET, "Zarqa", "Salary", "4111"):
        assert part.lower() not in out.lower()
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["files"]["total"] == {"files": 1, "bytes": 7}
    assert report["files"]["cloud"]["held_back"] == {"not read yet": 1}
    assert report["errors"]["incidents_by_code"] == {"ROOT_UNSAFE_PAUSED": 1}
    assert report["time"]["per_step"]["extract_text_job"]["total_ms"] == 12
    assert report["duplicates"] == {"EXACT OPEN": {"groups": 1, "files": 1}}
    assert report["time"]["search_by_words"]["count"] == 5
