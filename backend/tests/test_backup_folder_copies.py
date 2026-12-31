import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.models import AuditLog, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.backups import places
from app.services.workload import WorkLevel

_DB_NAME = os.getenv("DATABASE_URL", "").rsplit("/", 1)[-1]
needs_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)
NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)


def copy(kind, **flaws):
    return {"kind": kind, "complete": True, "old": False, "damaged": False, "gone": False, **flaws}


def test_verdicts():
    assert places.verdict([]) == "none"
    assert places.verdict([copy("same_drive"), copy("same_drive")]) == "same_drive_only"
    assert places.verdict([copy("other_drive"), copy("same_drive")]) == "nothing_away"
    assert places.verdict([copy("cloud"), copy("same_drive")]) == "one_copy"
    assert places.verdict([copy("cloud"), copy("other_drive")]) == "met"
    assert places.verdict([copy("cloud", old=True)]) == "old"
    assert places.verdict([copy("cloud"), copy("other_drive", old=True)]) == "one_copy"
    for flaw in ({"damaged": True}, {"gone": True}, {"complete": False}):
        assert places.verdict([copy("cloud"), copy("other_drive", **flaw)]) == "one_copy"
    assert places.verdict([copy("unknown")]) == "nothing_counts"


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


@needs_db
@pytest.mark.asyncio
async def test_a_folder_has_only_the_copies_a_run_recorded_for_it(db, tmp_path):
    for name in ("letters", "photos", "drive"):
        (tmp_path / name).mkdir()
    letters = WatchedRoot(
        name="letters", root_path=str(tmp_path / "letters"), processing_level=WorkLevel.READ
    )
    photos = WatchedRoot(
        name="photos", root_path=str(tmp_path / "photos"), processing_level=WorkLevel.READ
    )
    db.add_all([letters, photos])
    await db.commit()

    def run(action, days, details, dest):
        return AuditLog(
            action_type=action,
            source_path="x",
            dest_path=dest,
            details=details,
            created_at=NOW - timedelta(days=days),
            reversible=False,
        )

    drive = str(tmp_path / "drive")
    plain = {
        "status": "ok",
        "projects": {
            "letters (watched folder)": {
                "status": "ok",
                "dest": f"{drive}/roots/letters-{str(letters.id)[:8]}",
                "verification": {"ok": True},
            }
        },
    }
    snapshot = {
        "status": "ok",
        "repository": "rclone:remote:backups/repo",
        "paths": [str((tmp_path / "letters").resolve())],
    }
    db.add(run("BACKUP_SNAPSHOT", 3, plain, drive))
    db.add(run("RESTIC_SNAPSHOT", 1, snapshot, snapshot["repository"]))
    # A database copy alone is a copy of no folder.
    db.add(run("BACKUP_SNAPSHOT", 0, {"status": "ok", "projects": {}}, drive))
    await db.commit()

    async def told(at=NOW):
        return {f["name"]: f for f in await places.folder_copies(db, at)}

    letters_now = (await told())["letters"]
    assert [(c["kind"], c["gone"]) for c in letters_now["copies"]] == [
        ("cloud", False),
        ("same_drive", True),  # recorded, but the copy's folder was never made here
    ]
    assert letters_now["verdict"] == "one_copy"
    assert (await told())["photos"]["verdict"] == "none"
    Path(plain["projects"]["letters (watched folder)"]["dest"]).mkdir(parents=True)
    assert (await told())["letters"]["copies"][1]["gone"] is False
    assert (await told(NOW + timedelta(days=60)))["letters"]["verdict"] == "old"

    db.add(
        run(
            "RESTIC_CHECK",
            0,
            {"status": "failed", "repository": snapshot["repository"], "damaged": True},
            None,
        )
    )
    await db.commit()
    assert (await told())["letters"]["verdict"] == "same_drive_only"


@needs_db
@pytest.mark.asyncio
async def test_every_watched_folder_is_listed_with_why_it_is_left_out(db, tmp_path):
    db.add_all(
        [
            WatchedRoot(name="outer", root_path=str(tmp_path), processing_level="read"),
            WatchedRoot(name="inner", root_path=str(tmp_path / "in"), processing_level="list"),
            WatchedRoot(name="off", root_path="/elsewhere", processing_level="list"),
        ]
    )
    await db.commit()

    told = {f["name"]: (f["verdict"], f["note"]) for f in await places.folder_copies(db)}

    assert told["inner"] == ("with_outer", "outer")
    assert told["off"] == ("not_backed_up", "its level does not include reading the files")
    assert told["outer"] == ("none", None)
