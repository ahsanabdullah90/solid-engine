import os
import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Base, WatchedRoot
from app.db.models_incidents import SystemIncident
from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.backups import alerts, verified
from app.services import restic

_DB_NAME = os.getenv("DATABASE_URL", "").rsplit("/", 1)[-1]
pytestmark = [
    pytest.mark.skipif(
        not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
        reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
    ),
    pytest.mark.asyncio,
]

NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)
COPY = {
    "status": "ok",
    "method": {"method": "robocopy"},
    "projects": {"Alpha": {"status": "ok", "verification": {"ok": True}}},
}
SNAPSHOT = {"status": "ok", "repository": "/r", "summary": {"snapshot_id": "abc"}}


def row(action, days_ago, details, dest=None):
    return AuditLog(
        action_type=action,
        source_path="x",
        dest_path=dest,
        details=details,
        created_at=NOW - timedelta(days=days_ago),
        reversible=False,
    )


@pytest.fixture
async def db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    async with AsyncSessionLocal() as session:
        yield session
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _last_verified(db):
    return (await verified.backup_verdicts(db))[0]


async def test_a_compared_plain_copy_is_verified(db):
    db.add(row("BACKUP_SNAPSHOT", 2, COPY, "/drive"))
    db.add(row("BACKUP_SNAPSHOT", 1, {**COPY, "status": "partial"}, "/drive"))
    await db.commit()
    found = await _last_verified(db)
    assert (found["how"], found["place"], found["at"]) == (
        "copy_checked",
        "/drive",
        NOW - timedelta(days=2),
    )


async def test_a_snapshot_counts_only_once_a_check_or_test_covered_it(db):
    old, new = row("RESTIC_SNAPSHOT", 9, SNAPSHOT, "/r"), row("RESTIC_SNAPSHOT", 1, SNAPSHOT, "/r")
    db.add_all([old, new])
    await db.commit()
    assert await _last_verified(db) is None

    db.add(row("RESTIC_CHECK", 8, {"status": "ok", "repository": "/r"}))
    # A check that could not be done withdraws nothing.
    db.add(row("RESTIC_CHECK", 0, {"status": "failed", "repository": "/r", "damaged": False}))
    await db.commit()
    found = await _last_verified(db)
    assert (found["how"], found["at"]) == ("restic_check", old.created_at)

    db.add(row("RESTORE_TEST", 0, {"passed": True, "kind": "drill", "snapshot_id": str(new.id)}))
    await db.commit()
    found = await _last_verified(db)
    assert (found["how"], found["at"], found["snapshot_id"]) == ("drill", new.created_at, "abc")


async def test_the_warning_waits_seven_days_from_the_first_watched_folder(db, tmp_path):
    assert (await alerts.backup_health(db, NOW))["overdue"] is False  # nothing is watched
    db.add(WatchedRoot(name="docs", root_path=str(tmp_path), created_at=NOW - timedelta(days=3)))
    await db.commit()
    assert (await alerts.backup_health(db, NOW))["overdue"] is False
    later = NOW + timedelta(days=5)
    assert (await alerts.backup_health(db, later))["overdue"] is True

    db.add(row("BACKUP_SNAPSHOT", -4, COPY, "/drive"))  # made four days after NOW
    await db.commit()
    assert (await alerts.backup_health(db, later))["overdue"] is False


async def test_one_notice_until_the_backup_works_again(db):
    schedule = BackupSchedule(
        name="Nightly", kind=BackupJobKind.FULL_BACKUP, cadence=BackupCadence.DAILY
    )

    async def open_notices():
        rows = await db.scalars(select(SystemIncident).where(SystemIncident.resolved_at.is_(None)))
        return [r.message for r in rows]

    await alerts.note_outcome(db, schedule, "failed")
    await alerts.note_outcome(db, schedule, "missed (paused)")
    assert await open_notices() == ["The backup 'Nightly' did not work. See the Backups page."]
    await alerts.note_outcome(db, schedule, "ok")
    assert await open_notices() == []


async def test_damage_withdraws_everything_there_until_something_passes(db, tmp_path):
    db.add(WatchedRoot(name="docs", root_path=str(tmp_path), created_at=NOW - timedelta(days=30)))
    db.add(row("BACKUP_SNAPSHOT", 3, COPY, "/drive"))
    db.add(row("RESTIC_SNAPSHOT", 4, SNAPSHOT, "/r"))
    db.add(row("RESTIC_CHECK", 2, {"status": "ok", "repository": "/r"}))
    db.add(row("RESTIC_CHECK", 1, {"status": "failed", "repository": "/r", "damaged": True}))
    await db.commit()
    health = await alerts.backup_health(db, NOW)
    assert (await _last_verified(db))["place"] == "/drive"  # the other place
    assert health["damaged"] is True  # nothing verified was made since the damage

    db.add(row("BACKUP_SNAPSHOT", 0.8, COPY, "/drive"))
    await db.commit()
    assert (await alerts.backup_health(db, NOW))["damaged"] is False

    db.add(row("BACKUP_SNAPSHOT", 0.5, {**COPY, "status": "failed"}, "/drive"))
    db.add(row("RESTIC_CHECK", 0.4, {"status": "failed", "repository": "/other", "damaged": True}))
    await db.commit()
    assert (await alerts.backup_health(db, NOW))["damaged"] is True

    everything = {"status": "ok", "repository": "/other", "read_data_subset": "100%"}
    db.add(row("RESTIC_CHECK", 0.1, everything))
    await db.commit()
    assert (await alerts.backup_health(db, NOW))["damaged"] is False


async def test_the_other_computers_runs_do_not_count(db, tmp_path):
    db.add(WatchedRoot(name="docs", root_path=str(tmp_path), created_at=NOW - timedelta(days=30)))
    db.add(row("BACKUP_SNAPSHOT", 2, COPY, "/drive"))
    db.add(row("LOADED_ON_NEW_COMPUTER", 1, {}))
    await db.commit()
    assert await _last_verified(db) is None
    assert (await alerts.backup_health(db, NOW))["overdue"] is False  # seven days from loading
    assert (await alerts.backup_health(db, NOW + timedelta(days=7)))["overdue"] is True


@pytest.mark.skipif(not restic.available(), reason="restic is not installed")
async def test_real_restic_tells_damage_from_a_check_that_could_not_be_done(tmp_path, monkeypatch):
    monkeypatch.setenv("RESTIC_PASSWORD", "test")
    repo, data = tmp_path / "repo", tmp_path / "data.bin"
    data.write_bytes(os.urandom(200_000))
    env = {**os.environ}
    for command in (["init"], ["backup", str(data)]):
        subprocess.run(["restic", "-r", str(repo), *command], env=env, check=True)

    def check(repository, password="test"):
        proc = subprocess.run(
            ["restic", "-r", str(repository), "check", "--read-data"],
            env={**env, "RESTIC_PASSWORD": password},
            check=False,
            capture_output=True,
            text=True,
        )
        return proc.returncode != 0, verified.finds_damage(proc.stdout + proc.stderr)

    assert check(repo) == (False, False)
    assert check(repo, "wrong") == (True, False)
    assert check(tmp_path / "nowhere") == (True, False)
    max(repo.glob("data/*/*"), key=lambda p: p.stat().st_size).unlink()
    assert check(repo) == (True, True)


async def test_damage_a_restore_test_found_takes_a_passing_restore_test(db):
    backup = row("RESTIC_SNAPSHOT", 3, SNAPSHOT, "/r")
    db.add(backup)
    await db.commit()
    tested = {"snapshot_id": str(backup.id)}
    db.add(row("RESTORE_TEST", 2, {**tested, "passed": False, "damaged": True}))
    db.add(row("RESTIC_CHECK", 1, {"status": "ok", "repository": "/r"}))
    await db.commit()
    assert await verified.backup_verdicts(db) == (None, True)

    db.add(row("RESTORE_TEST", 0, {**tested, "passed": True, "kind": "drill"}))
    await db.commit()
    found, damaged = await verified.backup_verdicts(db)
    assert (found["how"], damaged) == ("drill", False)
