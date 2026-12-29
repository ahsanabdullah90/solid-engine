"""The activity log: every change and every job leaves an entry, and it holds nothing private."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.api import routes_activity
from app.config import settings
from app.db.models import ActivityEvent, Asset, AuditLog, Base, SentRecord, WatchedRoot, utcnow
from app.db.models_vault import VaultItem
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.modules.system_check import addons, check
from app.services import activity
from app.workers.arq_worker import WorkerSettings

_DB_NAME = make_url(settings.database_url).database or ""
requires_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture
async def empty_database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


_REAL_WRITES = activity._writes


@pytest.fixture(autouse=True)
def the_log_is_on(no_activity_log: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(activity, "_writes", _REAL_WRITES)


# Planted where a careless entry would pick them up.
PRIVATE = (
    "C:\\Users\\someone\\Documents\\divorce.pdf",
    "Alice Example",
    "35202-1234567-1",
    "4471",
    "sk-live-not-a-real-key",
)


@pytest.fixture
def entries(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """What would be written, without a database."""
    written: list[dict] = []

    async def record(action: str, result: str = "done", **fields: object) -> None:
        written.append({"action": action, "result": result, **fields})

    async def quiet(action: str, duration_ms: int) -> None:
        written.append({"action": action, "quiet": True})

    monkeypatch.setattr(activity, "record", record)
    monkeypatch.setattr(activity, "record_quiet", quiet)
    return written


async def _call(method: str, path: str, body: bytes = b"", headers: dict | None = None) -> int:
    import httpx

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        answer = await client.request(method, path, content=body, headers=headers or {})
    return answer.status_code


def _change_routes() -> list[tuple[str, str]]:
    return [
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method in ("post", "put", "patch", "delete")
    ]


async def test_every_change_route_leaves_an_entry(entries: list[dict]) -> None:
    routes = _change_routes()
    assert len(routes) > 30
    for method, path in routes:
        # Without the header the request is refused before anything happens: still written down.
        entries.clear()
        address = path.replace("{", "").replace("}", "")
        assert await _call(method, address) == 403, (method, path)
        assert [(e["result"], e["actor"]) for e in entries] == [("refused", "you")], (method, path)


async def test_reading_leaves_no_entry(entries: list[dict]) -> None:
    await _call("GET", "/api/nothing-here")
    assert entries == []


async def test_the_entry_names_the_route_and_the_id_and_nothing_sent_with_it(
    entries: list[dict], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="solid_engine")
    number = uuid.uuid4()
    body = repr(PRIVATE).encode()
    status = await _call(
        "POST",
        f"/api/incidents/{number}/resolve?note={PRIVATE[1]}",
        body,
        {"x-solid-request": "1", "content-type": "application/json", "x-key": PRIVATE[4]},
    )
    (entry,) = entries
    assert entry["action"] == "POST /api/incidents/{incident_id}/resolve"
    assert (entry["target_kind"], entry["target_id"]) == ("incident", str(number))
    assert entry["result"] == (
        "failed" if status >= 500 else "refused" if status >= 400 else "done"
    )
    written = repr(entries) + caplog.text
    assert not [secret for secret in PRIVATE if secret in written]


async def test_every_job_is_wrapped() -> None:
    jobs = [*WorkerSettings.functions, *(c.coroutine for c in WorkerSettings.cron_jobs)]
    assert len(jobs) > 25
    assert all(getattr(job, "records_activity", False) for job in jobs)
    # arq queues and finds a job by its name.
    assert "ingest_file_job" in {job.__name__ for job in WorkerSettings.functions}


async def test_a_job_says_how_it_went(entries: list[dict]) -> None:
    async def a_job(ctx: dict, file_path: str) -> dict:
        if file_path == "bad":
            raise OSError(PRIVATE[0])
        return {"status": "ok" if file_path else "failed"}

    run = activity.recorded(a_job)
    await run({"job_id": "j1"}, PRIVATE[0])
    await run({}, "")
    with pytest.raises(OSError):
        await run({}, "bad")
    assert [(e["result"], e.get("error")) for e in entries] == [
        ("done", None),
        ("failed", None),
        ("failed", "OSError"),
    ]
    assert not [secret for secret in PRIVATE if secret in repr(entries)]


async def test_a_job_cut_by_its_time_limit_is_written_down(entries: list[dict]) -> None:
    async def a_job(ctx: dict) -> None:
        await asyncio.sleep(30)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(activity.recorded(a_job)({}), 0.05)
    assert [(e["result"], e["error"]) for e in entries] == [("failed", "CancelledError")]


@pytest.mark.parametrize("fails", [False, True])
async def test_an_add_on_install_says_how_it_ended(
    entries: list[dict], monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    def install(key: str, step: object) -> None:
        if fails:
            raise OSError(PRIVATE[0])

    async def checked(**_k: object) -> None:
        return None

    monkeypatch.setattr(addons, "_install", install)
    monkeypatch.setattr(addons.embeddings, "active_model", lambda *_a: None)
    monkeypatch.setattr(check, "get_system_check", checked)
    monkeypatch.setattr(addons, "_state", {})
    await addons._run("speech")
    (entry,) = entries
    assert (entry["result"], entry["target_id"], entry["error"]) == (
        "failed" if fails else "done",
        "speech",
        "OSError" if fails else None,
    )
    assert PRIVATE[0] not in repr(entries)


@requires_db
async def test_a_sealed_files_name_is_not_shown(empty_database: None) -> None:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="x", root_path="/x")
        db.add(root)
        await db.flush()
        asset = Asset(root_id=root.id, full_path="/x/secret.pdf", filename="secret.pdf", ext=".pdf")
        db.add(asset)
        await db.flush()
        db.add(
            VaultItem(
                asset_id=asset.id,
                original_path="/x/secret.pdf",
                vault_path="/x/sealed",
                original_filename="secret.pdf",
                original_size_bytes=1,
                encrypted_size_bytes=2,
                plaintext_sha256="0" * 64,
                ciphertext_sha256="1" * 64,
            )
        )
        await db.commit()
        number = str(asset.id)
    await activity.record(
        "job classify_asset_job",
        name="classify_asset_job",
        target_kind="asset",
        target_id=number,
    )
    async with AsyncSessionLocal() as db:
        page = await routes_activity.list_activity(
            since=None,
            until=None,
            action="classify asset",
            result=None,
            actor="app",
            limit=10,
            offset=0,
            db=db,
        )
        export = await routes_activity.export_activity(
            since=None, until=None, action=None, result=None, actor=None, db=db
        )
    assert [(e.words, e.target_name) for e in page.entries] == [("Classify asset", "a sealed file")]
    text = export.body.decode("utf-8-sig")
    assert "a sealed file" in text and "secret" not in text


async def test_a_job_names_the_id_it_was_given(entries: list[dict]) -> None:
    async def a_job(ctx: dict, root_id: str, file_path: str) -> None:
        return None

    number = str(uuid.uuid4())
    await activity.recorded(a_job)({}, number, PRIVATE[0])
    (entry,) = entries
    assert (entry["target_kind"], entry["target_id"]) == ("root", number)
    assert activity._TARGET_ID.fullmatch(PRIVATE[2]) is None


async def test_a_timed_job_that_found_nothing_is_only_counted(entries: list[dict]) -> None:
    found = [{"status": "ok", "read": 0, "waiting": 0}, {"status": "ok", "read": 2, "waiting": 0}]

    async def a_job(ctx: dict) -> dict:
        return found.pop(0)

    run = activity.recorded(a_job, timed=True)
    await run({})
    await run({})
    assert [e.get("quiet", False) for e in entries] == [True, False]


async def test_a_log_that_cannot_be_written_does_not_stop_the_action(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> None:
        raise ConnectionError(PRIVATE[0])

    monkeypatch.setattr(activity, "AsyncSessionLocal", broken)
    await activity.record("something")
    await activity.record_quiet("something", 1)
    assert "Could not write" in caplog.text
    assert PRIVATE[0] not in caplog.text


@pytest.mark.parametrize("start", ["=", "+", "-", "@"])
def test_a_spreadsheet_does_not_run_a_file_name(start: str) -> None:
    assert routes_activity._cell(f"{start}cmd.pdf") == f"'{start}cmd.pdf"
    assert routes_activity._cell("report.pdf") == "report.pdf"


@requires_db
async def test_listing_filtering_export_and_removal(empty_database: None) -> None:
    async with AsyncSessionLocal() as db:
        await _list_filter_export_remove(db)


async def _list_filter_export_remove(db_session) -> None:  # type: ignore[no-untyped-def]
    old = ActivityEvent(
        at=utcnow() - timedelta(days=400), actor="app", action="job old_job", result="done"
    )
    db_session.add(old)
    db_session.add(
        SentRecord(
            service="deepseek",
            purpose="classify",
            file_names=["=a.pdf"],
            size_bytes=10,
            cost_usd=0.01,
            outcome="failed",
        )
    )
    await db_session.commit()
    await activity.record("job new_job", "failed", error="OSError")
    for _ in range(3):
        await activity.record_quiet("job quiet_job", 5)

    page = await routes_activity.list_activity(
        since=utcnow() - timedelta(days=1),
        until=None,
        action="job",
        result=None,
        actor=None,
        limit=100,
        offset=0,
        db=db_session,
    )
    counts = {e.action: e.count for e in page.entries}
    assert counts["job quiet_job"] == 3 and counts["job new_job"] == 1
    assert "job old_job" not in counts

    export = await routes_activity.export_sent(since=None, until=None, outcome=None, db=db_session)
    rows = list(csv.reader(io.StringIO(export.body.decode("utf-8-sig"))))
    assert rows[1][3] == "'=a.pdf"
    assert rows[1][5] == "0.01 (estimate)"

    assert await activity.delete_old_activity(db_session) == 1


@requires_db
async def test_an_entry_points_at_the_ledger_row_and_says_a_rule_did_it(
    empty_database: None,
) -> None:
    async def a_job(ctx: dict) -> None:
        async with AsyncSessionLocal() as db:
            db.add(AuditLog(action_type="TEST", details={"rule_id": "1"}))
            await db.commit()

    await activity.recorded(a_job)({"job_id": "j9"})
    async with AsyncSessionLocal() as db:
        entry = (await db.scalars(select(ActivityEvent))).one()
        row = (await db.scalars(select(AuditLog))).one()
    assert (entry.audit_log_id, entry.actor, entry.request_number) == (row.id, "rule", "j9")
