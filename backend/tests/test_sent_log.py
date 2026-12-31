"""The record of what left this PC: a row for every send, with file names and nothing more."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import SentRecord
from app.db.session import AsyncSessionLocal, Base, create_tables_dev, engine
from app.main import app
from app.modules.backups import runner
from app.services import cloud_door, sent_log
from app.services.privacy import GateAnswer

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

REQUEST: dict[str, Any] = {
    "model": "claude-haiku-5-5",
    "max_tokens": 10,
    "messages": [{"role": "user", "content": "Timber quote for the barn"}],
}


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture(autouse=True)
def _made_up_files(monkeypatch: pytest.MonkeyPatch) -> None:
    async def may_go(*_a: object, **_k: object) -> bool:
        return False  # no record behind the name; `test_private_inside_open.py` tests the look

    monkeypatch.setattr(cloud_door, "any_must_stay", may_go)


async def _rows() -> list[SentRecord]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(SentRecord).order_by(SentRecord.created_at))).all())


def _library(monkeypatch: pytest.MonkeyPatch, create: Any) -> None:
    library = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", lambda **_: library)


async def _send() -> Any:
    return await cloud_door.send(
        "claude",
        answer=GateAnswer(private=False),
        purpose="sorting",
        files=["/home/someone/clients/quote.pdf"],
        about=[uuid.uuid4()],
        request=REQUEST,
    )


async def test_the_row_is_there_before_the_send_and_completed_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before: list[str] = []

    async def create(**_: Any) -> Any:
        before.extend(row.outcome for row in await _rows())
        return SimpleNamespace(usage=SimpleNamespace(input_tokens=1000, output_tokens=10))

    _library(monkeypatch, create)
    await _send()

    assert before == ["started"]
    [row] = await _rows()
    assert (row.service, row.purpose, row.outcome) == ("claude", "sorting", "sent")
    assert row.file_names == ["quote.pdf"]  # never the folder
    assert row.size_bytes and row.cost_usd and row.finished_at
    kept = str({column.name: getattr(row, column.name) for column in row.__table__.columns})
    assert "Timber" not in kept and "clients" not in kept


async def test_a_failed_send_still_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    async def create(**_: Any) -> Any:
        raise TimeoutError("no answer")

    _library(monkeypatch, create)
    with pytest.raises(TimeoutError):
        await _send()
    [row] = await _rows()
    assert row.outcome == "failed"


async def test_nothing_is_sent_when_the_row_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    async def create(**kwargs: Any) -> Any:
        sent.append(kwargs)

    async def broken(**_: Any) -> Any:
        raise OSError("no record")

    _library(monkeypatch, create)
    monkeypatch.setattr(sent_log, "start", broken)
    with pytest.raises(OSError):
        await _send()
    assert sent == []


@pytest.mark.parametrize(
    ("repository", "status", "outcome"),
    [
        ("rclone:drive:Backups/repo", "ok", "sent"),
        ("rclone:drive:Backups/repo", "failed", "failed"),
        ("rclone:drive:Backups/repo", "unavailable", "not_sent"),
        ("/mnt/backup-drive/repo", "ok", None),  # stays on this PC
    ],
)
async def test_a_backup_off_this_pc_has_a_row(
    repository: str, status: str, outcome: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def backup(paths: list[Any], **_: Any) -> dict[str, Any]:
        return {"status": status, "summary": {"data_added": 2048}}

    monkeypatch.setattr(runner, "run_restic_backup", backup)
    await runner.restic_backup_with_record(["/somewhere"], repository=repository)
    rows = await _rows()
    assert [(r.service, r.outcome, r.file_names) for r in rows] == (
        [("cloud backup", outcome, [])] if outcome else []
    )


async def test_a_backup_that_times_out_still_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    def backup(paths: list[Any], **_: Any) -> dict[str, Any]:
        raise OSError("stopped")

    monkeypatch.setattr(runner, "run_restic_backup", backup)
    with pytest.raises(OSError):
        await runner.restic_backup_with_record(["/somewhere"], repository="rclone:drive:repo")
    assert [r.outcome for r in await _rows()] == ["failed"]


async def test_the_list_is_newest_first_and_paged() -> None:
    for name in ("first.txt", "second.txt", "third.txt"):
        await sent_log.start(service="claude", purpose="sorting", files=[name])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        page = (await client.get("/api/sent", params={"limit": 2})).json()
        rest = (await client.get("/api/sent", params={"limit": 2, "offset": 2})).json()
    assert page["total"] == 3
    assert [item["file_names"] for item in page["items"] + rest["items"]] == [
        ["third.txt"],
        ["second.txt"],
        ["first.txt"],
    ]
    assert page["items"][0]["outcome"] == "started"
