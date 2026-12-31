"""A database copy from another computer, loaded into an empty installation."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from psycopg import sql
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    LinkTargetType,
    MoveSet,
    ProposalActionType,
    ProposalStatus,
)
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_rules import SmartRule
from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
from app.db.session import get_db
from app.main import app
from app.services import new_pc, update_restore
from app.services.hashing import compute_sha256
from app.services.local_runtime import db_params, pg_binary

pytestmark = pytest.mark.skipif(
    not os.getenv("RUN_DB_TESTS"), reason="needs a throwaway database (RUN_DB_TESTS=1)"
)


def _run(database: str, *statements: str) -> list:
    rows: list = []
    with update_restore._connect(database) as conn:
        for statement in statements:
            cursor = conn.execute(statement)
            rows = cursor.fetchall() if cursor.description else []
    return rows


def _create(name: str) -> None:
    with update_restore._connect("postgres") as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def pcs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, str]]:
    """(the other computer's database, this computer's empty one), at this version."""
    stem = f"pc_{uuid.uuid4().hex[:8]}"
    old, new = f"{stem}_old_test", f"{stem}_new_test"
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    for name in (old, new):
        _create(name)
        url = make_url(settings.database_url).set(database=name)
        monkeypatch.setattr(settings, "database_url", url.render_as_string(hide_password=False))
        new_pc._bring_up_to_date(name)
    yield old, new
    with update_restore._connect("postgres") as conn:
        for (name,) in conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)", (stem,)
        ).fetchall():
            update_restore._drop(conn, name)


def _copy_of(database: str, folder: Path) -> Path:
    p = db_params()
    dump = folder / "solid_engine_db_2026-01-01_000000.dump"
    subprocess.run(
        [
            str(pg_binary("pg_dump") or "pg_dump"),
            "-h",
            str(p["host"]),
            "-p",
            str(p["port"]),
            "-U",
            str(p["user"]),
            "-Fc",
            "-f",
            str(dump),
            database,
        ],
        env={**os.environ, "PGPASSWORD": str(p["password"])},
        check=True,
    )
    dump.with_suffix(".dump.sha256").write_text(f"{compute_sha256(dump)}  {dump.name}\n")
    return dump


ROOT_ID = "11111111-1111-1111-1111-111111111111"


def _waiting_work(database: str) -> None:
    """A rule, a schedule, an approved move, a waiting one and an open list, as the app writes them."""
    url = make_url(settings.database_url).set(database=database, drivername="postgresql+psycopg")
    engine = create_engine(url)
    with Session(engine) as db:
        asset = Asset(
            root_id=uuid.UUID(ROOT_ID),
            full_path="D:\\Papers\\a.txt",
            filename="a.txt",
            ext=".txt",
            size_bytes=1,
        )
        db.add(asset)
        db.flush()
        for status in (ProposalStatus.PROPOSED, ProposalStatus.APPROVED, ProposalStatus.REJECTED):
            db.add(
                ActionProposal(
                    langgraph_thread_id=status.value,
                    asset_id=asset.id,
                    action_type=ProposalActionType.MOVE,
                    payload={},
                    reason="",
                    status=status,
                )
            )
        db.add(
            SmartRule(
                name="r",
                ext=".txt",
                target_type=LinkTargetType.PROJECT,
                target_id=uuid.uuid4(),
                enabled=True,
            )
        )
        db.add(
            BackupSchedule(
                name="nightly",
                kind=BackupJobKind.FULL_BACKUP,
                cadence=BackupCadence.DAILY,
                enabled=True,
            )
        )
        db.add(MoveSet(status="OPEN", fingerprint="f", waiting=1))
        db.add(
            SystemIncident(
                service="api", severity=IncidentSeverity.ERROR, error_code="X", message="m"
            )
        )
        db.add(
            CloudReconciliationRecord(
                remote_name="od",
                asset_id=asset.id,
                safe_to_offload=True,
                filename="a.txt",
                state=CloudSyncState.SYNCED_VERIFIED,
            )
        )
        db.commit()
    engine.dispose()


def _fill_the_other_computer(database: str) -> None:
    _run(
        database,
        "INSERT INTO watched_roots (id, name, root_path, local_only, is_project_container, "
        "ignore_globs, enabled, use_polling, poll_interval_seconds, processing_level, "
        f"folder_levels, created_at) VALUES ('{ROOT_ID}', 'Papers', 'D:\\Papers', false, false, "
        "'[]', true, false, 10, 'full', '{}', now())",
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('backup_target_dir', '\"E:\\\\\\\\Backups\"', now()), "
        "('backup_install', '{\"folder\": \"old-pc\"}', now()), "
        "('workload', '{\"approval_mode\": \"auto\"}', now())",
        "INSERT INTO storage_volumes (id, mount_point, label, kind, is_online, paused_root_ids, last_verify, created_at) VALUES "
        f"(gen_random_uuid(), 'E:', 'stick', 'REMOVABLE', false, '[\"{ROOT_ID}\"]', '{{}}', now())",
        "INSERT INTO audit_logs (id, action_type, details, reversible, created_at) VALUES "
        "(gen_random_uuid(), 'MOVE_PENDING', '{}', true, now()), "
        "(gen_random_uuid(), 'CLOUD_UPLOAD_VERIFIED', '{}', false, now())",
    )


def test_the_copy_becomes_the_database_with_everything_switched_off(
    pcs: tuple[str, str], tmp_path: Path
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    _waiting_work(old)
    dump = _copy_of(old, tmp_path)
    before = compute_sha256(dump)

    kept = new_pc.load_copy(dump)

    assert _run(new, "SELECT enabled, local_only, root_path FROM watched_roots") == [
        (False, True, "D:\\Papers")
    ]
    ((place,),) = _run(new, "SELECT cloud_place FROM watched_roots")
    assert len(place) == 8 and place != ROOT_ID[:8]  # not the other computer's
    stored = dict(_run(new, "SELECT key, value FROM app_settings"))
    assert "backup_target_dir" not in stored
    install = stored["backup_install"]
    assert install["folder"] != "old-pc" and install["top_repository"] == ""
    assert stored["workload"]["approval_mode"] == "manual"
    assert stored["private_categories_stay_local"] is True and stored["watcher_global_pause"] == []
    assert _run(new, "SELECT action_type, reversible FROM audit_logs ORDER BY 1") == [
        ("CLOUD_UPLOAD_ELSEWHERE", False),
        ("LOADED_ON_NEW_COMPUTER", False),
        ("MOVE_NOT_DONE", False),
    ]
    assert _run(new, "SELECT langgraph_thread_id, status FROM action_proposals ORDER BY 1") == [
        ("APPROVED", "EXPIRED"),
        ("PROPOSED", "EXPIRED"),
        ("REJECTED", "REJECTED"),
    ]
    assert _run(new, "SELECT enabled FROM smart_rules") == [(False,)]
    assert _run(new, "SELECT enabled FROM backup_schedules") == [(False,)]
    assert _run(new, "SELECT status FROM move_sets") == [("STOPPED",)]
    assert _run(new, "SELECT paused_root_ids FROM storage_volumes") == [([],)]
    assert _run(new, "SELECT safe_to_offload FROM cloud_reconciliation_records") == [(False,)]
    assert _run(
        new, "SELECT resolved_at IS NOT NULL, context->>'closed' FROM system_incidents"
    ) == [(True, "Came from another computer.")]
    ((details,),) = _run(
        new, "SELECT details FROM audit_logs WHERE action_type = 'LOADED_ON_NEW_COMPUTER'"
    )
    assert (
        details["copy"] == dump.name and details["kept_database"] == kept and details["copy_date"]
    )
    assert str(tmp_path) not in json.dumps(details)
    assert _run(kept, "SELECT count(*) FROM watched_roots") == [(0,)]  # kept, not dropped
    assert compute_sha256(dump) == before and len(list(tmp_path.glob("*.dump*"))) == 2


def test_what_was_spent_today_stays_counted(pcs: tuple[str, str], tmp_path: Path) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    spend = (
        "INSERT INTO api_usage_logs (id, provider, model, input_tokens, output_tokens, "
        "estimated_cost_usd, reserved, created_at) VALUES "
        "(gen_random_uuid(), 'claude', 'm', 1, 1, {cost}, false, {when})"
    )
    _run(old, spend.format(cost=0.25, when="now()"))
    _run(new, spend.format(cost=2.0, when="now()"))
    _run(new, spend.format(cost=7.0, when="now() - interval '3 days'"))

    new_pc.load_copy(_copy_of(old, tmp_path))

    total = _run(new, "SELECT sum(estimated_cost_usd)::float FROM api_usage_logs")
    assert total == [(2.25,)]  # today's of both; this computer's older days stay in the kept one


def test_a_computer_in_use_is_never_replaced(pcs: tuple[str, str], tmp_path: Path) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump = _copy_of(old, tmp_path)
    _fill_the_other_computer(new)

    with pytest.raises(new_pc.NewPcError, match="already has folders"):
        new_pc.load_copy(dump)

    assert _run(new, "SELECT enabled FROM watched_roots") == [(True,)]


@pytest.mark.parametrize("spoil", ["changed", "no checksum", "newer"])
def test_a_copy_that_cannot_be_trusted_changes_nothing(
    pcs: tuple[str, str], tmp_path: Path, spoil: str
) -> None:
    old, new = pcs
    if spoil == "newer":
        _run(old, "UPDATE alembic_version SET version_num = '9999_from_the_future'")
    dump = _copy_of(old, tmp_path)
    if spoil == "changed":
        dump.write_bytes(dump.read_bytes() + b"x")
    if spoil == "no checksum":
        dump.with_suffix(".dump.sha256").unlink()

    with pytest.raises(update_restore.UpdateRestoreError):
        new_pc.load_copy(dump)

    assert _run(new, "SELECT datname FROM pg_database WHERE datname = current_database()")
    with update_restore._connect("postgres") as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT datname FROM pg_database WHERE starts_with(datname, %s)", (new,)
            ).fetchall()
        ]
    assert names == [new]


@pytest.mark.parametrize("bytes_", [b"\xff\xfe\x00bad", b""])
def test_a_checksum_file_that_is_not_text_is_refused_plainly(
    pcs: tuple[str, str], tmp_path: Path, bytes_: bytes
) -> None:
    dump = _copy_of(pcs[0], tmp_path)
    dump.with_suffix(".dump.sha256").write_bytes(bytes_)

    with pytest.raises(new_pc.NewPcError, match="no checksum"):
        new_pc.load_copy(dump)


async def test_the_app_says_it_is_paused_and_resume_switches_no_folder_on(
    pcs: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    new_pc.load_copy(_copy_of(old, tmp_path))
    url = make_url(settings.database_url).set(database=new)
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def this_database():
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, this_database)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    ) as web:
        status = await web.get("/api/watcher/status")
        resumed = await web.post("/api/watcher/pause-all", json={"paused": False})
    await engine.dispose()

    assert (status.status_code, status.json()["paused"]) == (200, True)
    assert (resumed.status_code, resumed.json()["paused"]) == (200, False)
    assert _run(new, "SELECT enabled FROM watched_roots") == [(False,)]
