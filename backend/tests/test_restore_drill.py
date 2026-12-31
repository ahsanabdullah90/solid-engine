"""The restore drill: what is damaged, what only changed, and that no copy is left behind."""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
from collections import namedtuple
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AuditLog, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.modules.backups import drill, drill_schedule
from app.modules.backups.alerts import backup_health
from app.modules.backups.runner import collect_backup_folders
from app.services import long_run
from app.services.hashing import compute_sha256

OLD = (datetime.now(UTC) - timedelta(days=3)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def _not_closing() -> Iterator[None]:
    long_run._closing.clear()  # an earlier test that stops a part leaves it set
    yield
    long_run._closing.clear()


def _write(path: Path, text: str, when: datetime = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def _record(path: Path) -> drill.Record:
    return drill.Record("a", str(path), compute_sha256(path), path.stat().st_size, OLD)


# ------------------------------------------------------------------------------ one file judged
def test_a_file_saved_shortly_before_the_backup_and_not_yet_read_again_is_good(
    tmp_path: Path,
) -> None:
    live = _write(tmp_path / "a.txt", "as read")
    record = _record(live)
    _write(live, "saved again, then backed up", OLD + timedelta(hours=1))
    copy = shutil.copy2(live, tmp_path / "copy.txt")

    assert drill.judge(record, Path(copy)) == drill.GOOD


def test_other_bytes_under_an_unchanged_date_are_damage(tmp_path: Path) -> None:
    live = _write(tmp_path / "a.txt", "as read")
    record = _record(live)
    copy = _write(tmp_path / "copy.txt", "as rEad")

    assert drill.judge(record, copy) == drill.DAMAGED
    _write(live, "changed since, longer", datetime.now(UTC))
    assert drill.judge(record, copy) == drill.DAMAGED  # still the record's size and date


def test_a_file_changed_since_the_backup_is_no_fault(tmp_path: Path) -> None:
    live = _write(tmp_path / "a.txt", "as read")
    record = _record(live)
    copy = _write(tmp_path / "copy.txt", "an older state of it", OLD - timedelta(days=1))
    _write(live, "changed", datetime.now(UTC))

    assert drill.judge(record, copy) == drill.CHANGED
    assert drill.judge(record, None) == drill.CHANGED


def test_an_unchanged_file_that_is_not_in_the_backup_is_damage(tmp_path: Path) -> None:
    live = _write(tmp_path / "a.txt", "as read")

    assert drill.judge(_record(live), None) == drill.DAMAGED


def test_a_path_becomes_a_pattern_that_matches_only_itself() -> None:
    for name in ("plan [1].txt", "what?.txt", "a*b.txt", "رپورٹ.pdf", "odd].txt"):
        pattern = drill.literal_pattern(f"/C/x/{name}")
        assert fnmatch.fnmatchcase(f"/C/x/{name}", pattern), name
    assert not fnmatch.fnmatchcase("/C/x/plan 1.txt", drill.literal_pattern("/C/x/plan [1].txt"))


# ------------------------------------------------------------------------------------ the drill
async def _backed_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 12) -> Path:
    """A watched folder, what the app knows of its files, and a plain copy of it."""
    monkeypatch.setattr(drill, "data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(drill, "on_battery", lambda: False)
    watched, copy = tmp_path / "Papers", tmp_path / "backup" / "roots" / "papers"
    files = [_write(watched / f"file {n}.txt", f"words {n}" * 5) for n in range(count)]
    shutil.copytree(watched, copy)
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AuditLog))
        root = WatchedRoot(name="Papers", root_path=str(watched))
        db.add(root)
        await db.flush()
        db.add_all(
            Asset(
                root_id=root.id,
                full_path=str(file),
                filename=file.name,
                ext=".txt",
                size_bytes=file.stat().st_size,
                sha256=compute_sha256(file),
                file_modified_at=OLD,
                created_at=OLD,
            )
            for file in files
        )
        await db.flush()
        folders = await collect_backup_folders(db)
        reports = {f["name"]: {"status": "ok", "dest": str(copy)} for f in folders}
        db.add(
            AuditLog(
                action_type="BACKUP_SNAPSHOT",
                source_path="x",
                dest_path=str(tmp_path / "backup"),
                details={"status": "ok", "projects": reports},
                reversible=False,
            )
        )
        await db.commit()
    return copy


async def _run() -> dict:
    async with AsyncSessionLocal() as db:
        return await drill.run_drill(db)


async def _tests_recorded() -> list[AuditLog]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(AuditLog).where(AuditLog.action_type == "RESTORE_TEST"))
        return list(rows)


def _left(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "data" / drill.SCRATCH).iterdir())


async def test_a_good_copy_passes_and_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)

    report = await _run()

    assert (report["passed"], report["files"]["good"], report["damaged"]) == (True, 12, False)
    assert _left(tmp_path) == []
    assert len(await _tests_recorded()) == 1


async def test_a_damaged_file_fails_the_drill_and_is_named_by_id_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await _backed_up(tmp_path, monkeypatch)
    bad = copy / "file 3.txt"
    _write(bad, "WORDS 3" * 5)  # same size and date

    report = await _run()

    assert (report["passed"], report["damaged"], len(report["damaged_assets"])) == (False, True, 1)
    assert "file 3" not in str(report)
    assert _left(tmp_path) == []
    assert bad.exists()  # nothing in the backup is removed


async def test_copies_left_by_a_power_cut_are_cleared_and_only_those(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch, count=2)
    outside = _write(tmp_path / "keep" / "mine.txt", "mine")
    old_run = _write(tmp_path / "data" / drill.SCRATCH / "old" / "0.txt", "left over")
    (old_run.parent / "link").symlink_to(outside.parent, target_is_directory=True)

    report = await _run()

    assert _left(tmp_path) == [] and outside.read_text(encoding="utf-8") == "mine"
    assert report["passed"] is True


async def test_no_room_and_a_missing_drive_record_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await _backed_up(tmp_path, monkeypatch)
    usage = namedtuple("usage", "total used free")
    with monkeypatch.context() as patch:
        patch.setattr(drill.shutil, "disk_usage", lambda _path: usage(1, 1, 0))
        assert "free space" in (await _run())["could_not"]
    shutil.rmtree(copy)

    assert "drive" in (await _run())["could_not"]
    assert await _tests_recorded() == []
    assert _left(tmp_path) == []


async def test_a_scratch_folder_in_a_watched_or_synced_place_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(drill, "is_cloud_target", lambda _path: True)
        assert "cloud" in (await _run())["could_not"]
    patch_to = tmp_path / "Papers" / "data"
    monkeypatch.setattr(drill, "data_root", lambda: patch_to)

    assert "watched" in (await _run())["could_not"]
    assert not patch_to.exists()


async def test_on_battery_it_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drill, "on_battery", lambda: True)

    assert await _run() == {"waiting": "battery"}


async def test_a_closing_app_stops_it_without_a_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    monkeypatch.setattr(long_run, "closing", lambda: True)

    assert await _run() == {"waiting": "closing"}
    assert await _tests_recorded() == [] and _left(tmp_path) == []


async def test_restic_gets_exact_paths_back_with_brackets_and_urdu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    watched = tmp_path / "Papers"
    named = {"plan [1].txt": "one", "رپورٹ *.txt": "two"}
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot).where(WatchedRoot.name == "Papers"))
        for name, text in named.items():
            file = _write(watched / name, text)
            db.add(
                Asset(
                    root_id=root.id,
                    full_path=str(file),
                    filename=name,
                    ext=".txt",
                    size_bytes=file.stat().st_size,
                    sha256=compute_sha256(file),
                    file_modified_at=OLD,
                    created_at=OLD,
                )
            )
        log = await db.scalar(select(AuditLog))
        log.details = {"status": "ok", "paths": [str(watched)], "summary": {"snapshot_id": "s1"}}
        await db.commit()

    def restore(repo, snapshot, patterns, *, target, env):
        for file in watched.iterdir():
            inside = drill.snapshot_path(str(file))
            if any(fnmatch.fnmatchcase(inside, pattern) for pattern in patterns):
                there = Path(target) / inside.lstrip("/")
                there.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, there)
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(drill.restic, "available", lambda: True)
    monkeypatch.setattr(drill.restic, "restore_files", restore)
    monkeypatch.setattr(drill, "effective_restic_repository", lambda *_: "repo")
    monkeypatch.setattr(drill, "build_restic_env", dict)

    report = await _run()

    assert (report["passed"], report["files"]["good"]) == (True, 14), report


async def test_the_database_copy_is_restored_and_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.database_copy import backup_postgres_db

    await _backed_up(tmp_path, monkeypatch)
    dump = backup_postgres_db(str(tmp_path / "dumps"))
    if dump.get("status") != "ok":
        pytest.skip(f"no dump here: {dump.get('error')}")
    async with AsyncSessionLocal() as db:
        log = await db.scalar(select(AuditLog))
        log.details = {**log.details, "database": dump}
        await db.commit()

    report = await _run()

    assert report["database"]["ok"] is True and report["passed"] is True, report


def test_a_file_open_elsewhere_or_left_out_is_never_called_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _write(tmp_path / "a.txt", "as read")
    record = _record(live)
    copy = _write(tmp_path / "copy.txt", "other words")
    assert drill.judge(record, None, missing_is_damage=False) == drill.CHANGED

    real = drill.compute_sha256
    monkeypatch.setattr(
        drill, "compute_sha256", lambda path: None if Path(path) == live else real(path)
    )
    assert drill.judge(record, copy) == drill.CHANGED


def test_only_broken_stored_data_counts_as_damage_in_restic_output() -> None:
    output = (
        "ignoring error for /C/x/a.bin: ciphertext verification failed\n"
        "ignoring error for /C/x/b.bin: StreamPack: ReadFull: unexpected EOF\n"
        "ignoring error for /C/x/c.bin: UtimesNano: no such file or directory\n"
        "ignoring error for /C/x/d.bin: StreamPack: read: input/output error\n"
        "Fatal: There were 4 errors\n"
    )
    assert drill.restore_damage(output) == {"/C/x/a.bin", "/C/x/b.bin"}


def test_a_broken_file_is_found_even_when_restic_names_it_differently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [
        drill.Item(drill.Record(str(n), f"/x/{n}.bin", "0" * 64, 1, 0.0), Path(f"/x/{n}.bin"), None)
        for n in (1, 2)
    ]

    def fake(repository: str, snapshot: str, patterns: list, target: str, env: dict) -> Any:
        asked = " ".join(patterns)
        lines = "ignoring error for /x/***.bin: ciphertext verification failed\n"
        return SimpleNamespace(
            returncode=1 if "2.bin" in asked else 0, stdout="", stderr=lines * ("2.bin" in asked)
        )

    monkeypatch.setattr(drill.restic, "restore_files", fake)
    monkeypatch.setattr(drill, "build_restic_env", dict)

    got = drill._fetch_restic(items, tmp_path, "repo:elsewhere", "abc")

    assert [one.broken for one in got] == [False, True]


async def test_a_drive_pulled_out_mid_copy_is_not_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await _backed_up(tmp_path, monkeypatch)

    def pulled(source: Path, target: Path) -> None:
        shutil.rmtree(copy, ignore_errors=True)
        raise FileNotFoundError(2, "gone")

    monkeypatch.setattr(drill.shutil, "copy2", pulled)

    assert "drive" in (await _run())["could_not"]
    assert await _tests_recorded() == []


async def test_a_file_found_damaged_is_tested_first_the_next_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await _backed_up(tmp_path, monkeypatch)
    _write(copy / "file 3.txt", "WORDS 3" * 5)
    first = await _run()
    monkeypatch.setattr(drill, "SAMPLE", 1)  # by chance alone it would mostly be missed
    monkeypatch.setattr(drill, "ENOUGH", 1)

    again = await _run()

    assert again["damaged_assets"] == first["damaged_assets"] and not again["passed"]
    _write(copy / "file 3.txt", "words 3" * 5)
    assert (await _run())["passed"] is True


async def test_a_small_backup_passes_when_all_of_it_is_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch, count=2)

    assert (await _run())["passed"] is True


@pytest.mark.skipif(not shutil.which("restic"), reason="restic is not installed")
async def test_a_damaged_pack_in_a_real_restic_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch, count=1)
    watched, repo = tmp_path / "Papers", tmp_path / "repo"
    big = _write(watched / "big [1].bin", "")
    big.write_bytes(os.urandom(2_000_000))
    os.utime(big, (OLD.timestamp(), OLD.timestamp()))
    env = {
        **os.environ,
        "RESTIC_PASSWORD": "a-made-up-pass-4417",
        "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
    }

    def restic_cli(*args: str) -> str:
        command = ["restic", "-r", str(repo), *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout

    restic_cli("init")
    out = restic_cli("backup", "--json", str(watched))
    snapshot = json.loads(out.strip().splitlines()[-1])["snapshot_id"]
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot).where(WatchedRoot.name == "Papers"))
        db.add(
            Asset(
                root_id=root.id,
                full_path=str(big),
                filename=big.name,
                ext=".bin",
                size_bytes=big.stat().st_size,
                sha256=compute_sha256(big),
                file_modified_at=OLD,
                created_at=OLD,
            )
        )
        log = await db.scalar(select(AuditLog))
        log.details = {
            "status": "ok",
            "paths": [str(watched)],
            "summary": {"snapshot_id": snapshot},
        }
        await db.commit()
    monkeypatch.setattr(drill, "effective_restic_repository", lambda *_: str(repo))
    monkeypatch.setattr(drill, "build_restic_env", lambda: env)

    assert (await _run())["passed"] is True
    pack = max((repo / "data").rglob("*/*"), key=lambda p: p.stat().st_size)
    pack.chmod(0o600)
    with pack.open("r+b") as handle:
        handle.seek(100_000)
        handle.write(b"X" * 16)

    report = await _run()

    assert (report["passed"], report["damaged"], len(report["damaged_assets"])) == (False, True, 1)


async def test_the_weekly_run_keeps_what_happened_and_says_when_it_is_stuck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await _backed_up(tmp_path, monkeypatch)
    monkeypatch.setattr(drill_schedule, "check_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(drill_schedule, "publish_event", AsyncMock())
    kept = tmp_path / "away"
    copy.rename(kept)  # the drive is not connected
    start = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        report = await drill_schedule.run_due_drill(db, start)
        assert "could_not" in report
        assert await drill_schedule.run_due_drill(db, start) is None  # not again at once
        status = await drill_schedule.drill_status(db, start + timedelta(weeks=3))
        assert status["could_not"]["why"] == report["could_not"] and not status["stuck"]
        status = await drill_schedule.drill_status(db, start + timedelta(weeks=4, minutes=1))
        assert status["stuck"] is True
        assert (await backup_health(db, start + timedelta(weeks=5)))["drill_stuck"] is True

        kept.rename(copy)
        _write(copy / "file 3.txt", "WORDS 3" * 5)
        later = start + timedelta(days=1)
        assert (await drill_schedule.run_due_drill(db, later))["damaged"] is True
        status = await drill_schedule.drill_status(db, later + timedelta(weeks=9))

    assert status["could_not"] is None and status["stuck"] is False
    assert [Path(name).name for name in status["result"]["damaged_names"]] == ["file 3.txt"]


async def test_the_weekly_run_waits_and_a_week_passes_between_two_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    guard = AsyncMock(return_value="battery")
    monkeypatch.setattr(drill_schedule, "check_guard", guard)
    now = datetime.now(UTC)

    async with AsyncSessionLocal() as db:
        assert await drill_schedule.run_due_drill(db, now) is None
        assert (await drill_schedule.drill_status(db, now))["waiting_since"]
        guard.return_value = None
        assert (await drill_schedule.run_due_drill(db, now))["passed"] is True
        assert await drill_schedule.run_due_drill(db, now + timedelta(days=6)) is None
        assert await drill_schedule.run_due_drill(db, now + timedelta(days=8)) is not None


async def test_no_backup_yet_is_not_a_test_that_could_not_be_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AsyncSessionLocal() as db:
        assert await drill_schedule.run_due_drill(db) is None
        assert (await drill_schedule.drill_status(db))["waiting_since"] is None


async def test_what_the_other_computer_did_is_not_shown_and_due_counts_from_the_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    monkeypatch.setattr(drill_schedule, "check_guard", AsyncMock(return_value=None))
    async with AsyncSessionLocal() as db:
        assert (await drill_schedule.run_due_drill(db))["passed"] is True
        await drill_schedule.save_state(db, due_since=OLD.isoformat(), left_over="old")
        db.add(AuditLog(action_type="LOADED_ON_NEW_COMPUTER", details={}, reversible=False))
        await db.commit()
        now = datetime.now(UTC)

        status = await drill_schedule.drill_status(db, now)
        assert status["result"] is None and status["next_due_at"] is None
        assert status["left_over"] is None and not status["stuck"]
        later = await drill_schedule.drill_status(db, now + timedelta(weeks=5))
        assert later["stuck"] is True
        assert await drill_schedule.run_due_drill(db, now) is None  # no backup from here yet


async def test_left_over_copies_are_cleared_when_no_drill_is_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _backed_up(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        await drill_schedule.save_state(db, last_done_at=datetime.now(UTC).isoformat())
        left = _write(tmp_path / "data" / drill.SCRATCH / "old" / "0.txt", "left over")

        assert await drill_schedule.run_due_drill(db) is None

    assert not left.exists()
