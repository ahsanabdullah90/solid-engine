"""Step 9: adaptive backups. Everything is mocked or inside tmp_path; no real tool is ever run."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import REPO_ROOT
from app.modules.backups import place as backup_place
from app.modules.backups import runner as backup_runner
from app.modules.backups import schedules as backup_schedules
from app.modules.backups.runner import (
    BackupSettingError,
    choose_backup_method,
    is_cloud_target,
    measure_backup_size,
    verify_copy,
)
from app.modules.system_check import addons
from app.services import database_copy, long_run, secret_store
from app.services.backup_folder import Install
from app.services.database_copy import prune_old_snapshots
from app.services.storage_places import detect_cloud_sync_folders

TOOLS_ALL = {"restic_ready": True, "rclone": True, "robocopy": True, "rsync": True, "windows": True}

INSTALL = Install("pc-1a2b3c")


# ------------------------------------------------------------------ selector
@pytest.fixture(autouse=True)
def _place_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use a stand-in database. The mark of a place: test_backup_place_mark.py."""

    async def no_problem(*a: object) -> None:
        return None

    monkeypatch.setattr(backup_runner, "place_problem", no_problem)


@pytest.fixture(autouse=True)
def _own_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use a stand-in database: the install's folder is given."""

    async def get_install(db: Any) -> Install:
        return INSTALL

    monkeypatch.setattr(backup_runner, "get_install", get_install)


@pytest.mark.parametrize(
    ("profile", "target", "expected"),
    [
        ({}, None, "off"),
        (TOOLS_ALL, "D:\\Backups", "restic"),
        ({**TOOLS_ALL, "restic_ready": False}, "D:\\Backups", "robocopy"),
        ({"rsync": True, "windows": False}, "/mnt/usb", "rsync"),
        ({"robocopy": True, "rsync": True, "windows": True}, "D:\\B", "robocopy"),
        ({"robocopy": True, "windows": True}, "gdrive:Backups", "off"),
        ({"rclone": True}, "gdrive:Backups", "off"),  # never unencrypted to a cloud place
        ({"windows": True}, "D:\\B", "off"),
        ({"restic_ready": True, "rclone": True}, "gdrive:B", "restic"),
    ],
)
def test_selector_picks_best_tool_or_says_off(
    profile: dict[str, Any], target: str | None, expected: str
) -> None:
    out = choose_backup_method(profile, target)
    assert out["method"] == expected
    assert (out["reason"] is not None) == (expected == "off")
    assert out["keeps_versions"] is (expected == "restic")


def test_off_reason_without_a_place_points_to_the_backups_page() -> None:
    assert "Choose a backup folder" in choose_backup_method({}, None)["reason"]


# ------------------------------------------------------------------ cloud folders
def test_cloud_sync_folder_detection_and_cloud_target(tmp_path: Path) -> None:
    one = tmp_path / "OneDrive"
    one.mkdir()
    (tmp_path / "Dropbox").mkdir()
    found = detect_cloud_sync_folders(
        env={"OneDrive": str(one), "OneDriveConsumer": str(one)}, home=tmp_path
    )
    names = [f["name"] for f in found]
    assert names.count("OneDrive") == 1 and "Dropbox" in names  # no duplicate OneDrive
    assert is_cloud_target(str(one / "Backups"), found)
    assert is_cloud_target("gdrive:x", [])
    assert not is_cloud_target(str(tmp_path / "plain"), found)


# ------------------------------------------------------------------ verification
def _copy_tree(src: Path, dest: Path) -> None:
    import shutil

    shutil.copytree(src, dest, copy_function=shutil.copy2)


def test_verify_copy_passes_for_a_faithful_copy_and_flags_changes(tmp_path: Path) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("alpha")
    (src / "sub" / "b.txt").write_text("beta")
    _copy_tree(src, dest)
    ok = verify_copy(src, dest)
    assert ok["ok"] and ok["checked"] == 2 and ok["hashed"] == 2

    (dest / "a.txt").write_text("ALPHA")  # same size, same content length
    os.utime(dest / "a.txt", (os.stat(src / "a.txt").st_atime, os.stat(src / "a.txt").st_mtime))
    (dest / "sub" / "b.txt").unlink()
    bad = verify_copy(src, dest)
    problems = {m["file"]: m["problem"] for m in bad["mismatches"]}
    assert not bad["ok"]
    assert problems["a.txt"] == "content differs"
    assert problems[str(Path("sub") / "b.txt")] == "missing"


# ------------------------------------------------------------------ pruning after verify
def _dumps(folder: Path, n: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        d = folder / f"solid_engine_2026-12-{i + 1:02d}_000000.dump"
        d.write_bytes(b"dump")
        d.with_suffix(".dump.sha256").write_text("x")
        os.utime(d, (1_000_000 + i, 1_000_000 + i))


def _fake_dump(monkeypatch: pytest.MonkeyPatch, verify: tuple[bool, str]) -> None:
    def fake_run(cmd: Any, stdout: Any = None, **kw: Any) -> Any:
        if stdout is not None:
            stdout.write(b"PGDMP-data")
        return SimpleNamespace(returncode=0, stderr=b"", stdout=b"")

    monkeypatch.setattr(database_copy, "pg_dump_command", lambda *a: (["pg_dump"], None))
    monkeypatch.setattr(database_copy.subprocess, "run", fake_run)
    monkeypatch.setattr(database_copy, "pg_restore_list", lambda p, _timeout: verify)
    monkeypatch.setattr(database_copy, "db_params", lambda: {"user": "u", "database": "d"})


def test_prune_deletes_only_beyond_the_newest(tmp_path: Path) -> None:
    _dumps(tmp_path, 5)
    removed = prune_old_snapshots(tmp_path, keep_latest=3)
    assert len(removed) == 2
    assert len(list(tmp_path.glob("*.dump"))) == 3
    assert len(list(tmp_path.glob("*.sha256"))) == 3


def test_dump_prunes_only_after_it_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dumps(tmp_path / "db_snapshots", 5)
    _fake_dump(monkeypatch, (True, "ok"))
    res = backup_runner.backup_postgres_db(tmp_path, keep_latest=3)
    assert res["status"] == "ok" and res["verified"] is True
    assert len(res["pruned_old_dumps"]) == 3  # 6 dumps now, newest 3 kept
    assert len(list((tmp_path / "db_snapshots").glob("*.dump"))) == 3


def test_failed_verification_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dumps(tmp_path / "db_snapshots", 5)
    _fake_dump(monkeypatch, (False, "broken archive"))
    res = backup_runner.backup_postgres_db(tmp_path, keep_latest=3)
    assert res["status"] == "warning" and res["pruned_old_dumps"] == []
    assert len(list((tmp_path / "db_snapshots").glob("*.dump"))) == 6


def test_unverified_dumps_never_push_out_a_good_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snaps = tmp_path / "db_snapshots"
    _dumps(snaps, 2)  # two good copies
    good = sorted(p.name for p in snaps.glob("*.dump"))
    cut_off = snaps / "solid_engine_2026-12-09_000000.unverified.dump"
    cut_off.write_bytes(b"half")
    os.utime(cut_off, (1_500_000, 1_500_000))
    _fake_dump(monkeypatch, (False, "broken archive"))
    res = backup_runner.backup_postgres_db(tmp_path, keep_latest=2)
    bad = Path(res["dump_path"])
    assert res["status"] == "warning" and bad.name.endswith(".unverified.dump")
    # Only the newest unverified one is kept, and both good copies are still there.
    assert res["pruned_old_dumps"] == [cut_off.name]
    assert sorted(p.name for p in snaps.glob("*.dump")) == sorted([*good, bad.name])
    # Names carry the second they were made in: move it aside so the next run is another file.
    bad = bad.rename(snaps / "solid_engine_2026-12-08_000000.unverified.dump")

    _fake_dump(monkeypatch, (True, "ok"))
    res = backup_runner.backup_postgres_db(tmp_path, keep_latest=2)
    assert not res["dump_path"].endswith(".unverified.dump")
    assert Path(res["dump_path"]).exists()
    # The new good copy takes the older good one's place; the unverified one did not count.
    assert res["pruned_old_dumps"] == [good[0]]
    assert bad.exists() and (snaps / good[1]).exists()


def test_the_checks_for_database_copies_still_see_an_unverified_one(tmp_path: Path) -> None:
    (tmp_path / "db_snapshots").mkdir()
    (tmp_path / "db_snapshots" / "solid_engine_2026-12-09_000000.unverified.dump").write_bytes(b"x")
    assert backup_runner.plain_dumps_at(str(tmp_path)) == 1


def test_the_newest_good_copy_is_never_pruned(tmp_path: Path) -> None:
    _dumps(tmp_path, 3)
    prune_old_snapshots(tmp_path, keep_latest=0)
    assert [p.name for p in tmp_path.glob("*.dump")] == ["solid_engine_2026-12-03_000000.dump"]


@pytest.mark.parametrize("step", ["pg_dump", "pg_restore"])
def test_a_dump_that_times_out_leaves_no_file_behind(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dumps(tmp_path / "db_snapshots", 3)
    _fake_dump(monkeypatch, (True, "ok"))

    def times_out(*a: Any, stdout: Any = None, **k: Any) -> Any:
        if stdout is not None:
            stdout.write(b"PGDMP-half")
        raise subprocess.TimeoutExpired(step, 300)

    if step == "pg_dump":
        monkeypatch.setattr(database_copy.subprocess, "run", times_out)
    else:
        monkeypatch.setattr(database_copy, "pg_restore_list", times_out)
    with pytest.raises(subprocess.TimeoutExpired):
        database_copy.backup_postgres_db(tmp_path, keep_latest=3)
    # The three good copies and their checksums are all that is there.
    assert len(list((tmp_path / "db_snapshots").glob("*.dump"))) == 3
    assert len(list((tmp_path / "db_snapshots").glob("*.sha256"))) == 3


async def test_a_safety_copy_that_times_out_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def times_out(*a: Any, **k: Any) -> Any:
        raise subprocess.TimeoutExpired("pg_dump", 300)

    monkeypatch.setattr(backup_runner, "backup_postgres_db", times_out)
    result = await backup_runner.run_database_safety_copy(FakeDB())  # type: ignore[arg-type]
    assert result["status"] == "failed"
    assert result["error"] == "It took longer than 5 minutes and was stopped."


# ------------------------------------------------------------------ keep setting
class FakeDB:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    async def get(self, model: Any, key: str) -> Any:
        return self.rows.get(key)

    def add(self, row: Any) -> None:
        self.rows[row.key] = row

    async def commit(self) -> None:
        return None


async def test_keep_setting_validation_default_and_use() -> None:
    db = FakeDB()
    assert await backup_runner.get_keep_db_copies(db) == 14  # type: ignore[arg-type]
    for bad in (0, 366, -1, True):
        with pytest.raises(BackupSettingError):
            await backup_runner.set_keep_db_copies(db, bad)  # type: ignore[arg-type]
    assert await backup_runner.set_keep_db_copies(db, 365) == 365  # type: ignore[arg-type]
    assert await backup_runner.set_keep_db_copies(db, 1) == 1  # type: ignore[arg-type]
    assert await backup_runner.get_keep_db_copies(db) == 1  # type: ignore[arg-type]


async def test_backup_target_setting_beats_env_and_empty_means_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = FakeDB()
    monkeypatch.setattr(backup_runner.settings, "backup_target_dir", "E:\\FromEnv")
    assert await backup_runner.get_backup_target(db) == "E:\\FromEnv"  # type: ignore[arg-type]
    await backup_runner.set_backup_target(db, "D:\\Chosen")  # type: ignore[arg-type]
    assert await backup_runner.get_backup_target(db) == "D:\\Chosen"  # type: ignore[arg-type]
    await backup_runner.set_backup_target(db, "")  # type: ignore[arg-type]
    assert await backup_runner.get_backup_target(db) is None  # type: ignore[arg-type]


# ------------------------------------------------------------------ sizes
def test_size_of_database_copies_and_file_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_runner.shutil, "which", lambda n: None)
    own = tmp_path / INSTALL.folder
    _dumps(tmp_path / "db_snapshots", 2)  # not in its folder: not counted
    _dumps(own / "db_snapshots", 3)
    (own / "projects" / "a").mkdir(parents=True)
    (own / "projects" / "a" / "f.bin").write_bytes(b"x" * 100)
    (own / "roots" / "r").mkdir(parents=True)
    (own / "roots" / "r" / "g.bin").write_bytes(b"y" * 50)
    out = measure_backup_size(str(tmp_path), "robocopy", None, INSTALL)
    assert out["database"] == {"count": 3, "bytes": 12}
    assert out["files"]["bytes"] == 150
    off = measure_backup_size(str(tmp_path), "off", None, INSTALL)
    assert off["files"]["bytes"] is None and off["files"]["reason"]


def test_size_via_restic_and_rclone_uses_mocked_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        calls.append(cmd)
        if cmd[0] == "restic":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"total_size": 4096}), stderr="")
        if cmd[1] == "lsf":  # one old copy at the top, none in this computer's folder
            found = "" if INSTALL.folder in " ".join(cmd) else "solid_engine_old.dump\n"
            return SimpleNamespace(returncode=0, stdout=found, stderr="")
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"count": 2, "bytes": 77}), stderr=""
        )

    # A cloud place holds no plain database copies: they are counted on this computer.
    _dumps(tmp_path / "db_snapshots", 3)
    monkeypatch.setattr(backup_runner, "data_root", lambda: tmp_path)
    monkeypatch.setattr(backup_runner.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(backup_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(long_run, "run", fake_run)
    restic = measure_backup_size(
        "gdrive:B", "restic", "rclone:gdrive:B/solid-engine-restic", INSTALL
    )
    assert restic["files"]["bytes"] == 4096 and restic["database"]["bytes"] == 12
    assert restic["plain_dumps_in_cloud"] == 1
    rc = measure_backup_size("gdrive:B", "rclone_copy", None, INSTALL)
    assert rc["files"]["bytes"] == 77
    assert any(c[:3] == ["rclone", "size", "--json"] for c in calls)


async def test_sizes_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    backup_runner._SIZE_CACHE.clear()
    n = {"calls": 0}

    def fake(target: str, method: str, repo: str | None, install: Install) -> dict[str, Any]:
        n["calls"] += 1
        return {"database": {}, "files": {}}

    monkeypatch.setattr(backup_runner, "measure_backup_size", fake)
    await backup_runner.backup_sizes("D:\\x", "robocopy", None, INSTALL)
    await backup_runner.backup_sizes("D:\\x", "robocopy", None, INSTALL)
    assert n["calls"] == 1


# ------------------------------------------------------------------ schedules
def test_slot_decision_defers_then_misses_after_three_hours() -> None:
    from app.modules.backups.schedules import slot_decision

    slot = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)
    assert slot_decision(slot + timedelta(minutes=5), slot, None) == "run"
    assert slot_decision(slot + timedelta(minutes=5), slot, "battery") == "defer"
    assert slot_decision(slot + timedelta(hours=2, minutes=55), slot, "paused") == "defer"
    assert slot_decision(slot + timedelta(hours=3, minutes=5), slot, "busy") == "miss"


async def test_due_schedules_skip_while_a_backup_runs_and_defer_when_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
    from app.modules.backups import schedules as backup_schedules

    now = datetime(2026, 12, 13, 4, 10, tzinfo=UTC)
    sched = BackupSchedule(
        name="n",
        kind=BackupJobKind.FULL_BACKUP,
        cadence=BackupCadence.DAILY,
        hour=4,
        minute=0,
        weekday=0,
        enabled=True,
        last_run_at=now - timedelta(days=1),
        created_at=now - timedelta(days=5),
    )

    class DB:
        async def scalars(self, q: Any) -> Any:
            return SimpleNamespace(all=lambda: [sched])

        async def commit(self) -> None:
            return None

    async def blocked(db: Any) -> str:
        return "battery"

    monkeypatch.setattr(backup_schedules, "check_guard", blocked)
    ran = await backup_schedules.run_due_schedules(DB(), now)  # type: ignore[arg-type]
    assert ran[0]["status"] == "deferred"
    assert sched.last_run_at == now - timedelta(days=1)  # slot not claimed

    await backup_runner.backup_lock.acquire()
    try:
        assert await backup_schedules.run_due_schedules(DB(), now) == []  # type: ignore[arg-type]
    finally:
        backup_runner.backup_lock.release()


# ------------------------------------------------------------------ backup place validation
class _Roots:
    def __init__(self, roots: list[Any]) -> None:
        self.roots = roots

    async def scalars(self, q: Any) -> Any:
        return SimpleNamespace(all=lambda: self.roots)


async def test_the_app_folder_itself_is_refused_and_its_drive_not_suggested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # APP_ROOT is not patched here: it must still be the app's own folder.
    for folder in (REPO_ROOT, REPO_ROOT / "docs"):
        with pytest.raises(backup_place.BackupPlaceError, match="program folder"):
            await backup_place.validate_backup_target(_Roots([]), str(folder))  # type: ignore[arg-type]

    from app.db.models_system import VolumeKind
    from app.services import storage_volumes

    vol = SimpleNamespace(
        mount_point="C:\\", label="C", kind=VolumeKind.FIXED, total_bytes=100, used_bytes=1
    )
    monkeypatch.setattr(storage_volumes, "detect_local_volumes", lambda: [vol])
    monkeypatch.setattr(backup_place, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(
        backup_place.os.path, "splitdrive", lambda p: ("C:" if p == str(REPO_ROOT) else "Z:", p)
    )
    assert backup_place.suggest_backup_places()["drives"] == []


async def test_backup_place_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    good = tmp_path / "backups"
    good.mkdir()
    db = _Roots([SimpleNamespace(root_path=str(watched), name="Docs")])
    validate = backup_place.validate_backup_target

    assert await validate(db, "") == ""  # type: ignore[arg-type]
    assert await validate(db, str(good)) == str(good.resolve())  # type: ignore[arg-type]
    with pytest.raises(backup_place.BackupPlaceError, match="does not exist"):
        await validate(db, str(tmp_path / "nope"))  # type: ignore[arg-type]
    with pytest.raises(backup_place.BackupPlaceError, match="full folder path"):
        await validate(db, "relative\\dir")  # type: ignore[arg-type]
    with pytest.raises(backup_place.BackupPlaceError, match="watched folder"):
        await validate(db, str(watched))  # type: ignore[arg-type]
    inner = watched / "inside"
    inner.mkdir()
    with pytest.raises(backup_place.BackupPlaceError, match="watched folder"):
        await validate(db, str(inner))  # type: ignore[arg-type]
    # A folder that holds a watched folder, or the app, would pause them at the next start.
    with pytest.raises(backup_place.BackupPlaceError, match="holds the watched folder 'Docs'"):
        await validate(db, str(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(backup_place.BackupPlaceError, match="holds, or sits inside, the app"):
        await validate(_Roots([]), str(REPO_ROOT.parent))  # type: ignore[arg-type]
    monkeypatch.setattr(backup_place, "APP_ROOT", good)
    with pytest.raises(backup_place.BackupPlaceError, match="program folder"):
        await validate(db, str(good))  # type: ignore[arg-type]
    monkeypatch.undo()
    monkeypatch.setattr(backup_place.os, "access", lambda p, m: False)
    with pytest.raises(backup_place.BackupPlaceError, match="cannot write"):
        await validate(db, str(good))  # type: ignore[arg-type]


async def test_rclone_remote_needs_rclone(monkeypatch: pytest.MonkeyPatch) -> None:
    db = _Roots([])
    monkeypatch.setattr(backup_place.shutil, "which", lambda n: None)
    with pytest.raises(backup_place.BackupPlaceError, match="rclone"):
        await backup_place.validate_backup_target(db, "gdrive:B")  # type: ignore[arg-type]
    monkeypatch.setattr(backup_place.shutil, "which", lambda n: "/bin/rclone")
    assert await backup_place.validate_backup_target(db, "gdrive:B") == "gdrive:B"  # type: ignore[arg-type]


def test_suggestions_skip_the_app_drive_and_list_cloud_folders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models_system import VolumeKind
    from app.services import storage_volumes

    vol = lambda mp, free: SimpleNamespace(  # noqa: E731
        mount_point=mp, label=mp, kind=VolumeKind.REMOVABLE, total_bytes=100, used_bytes=100 - free
    )
    monkeypatch.setattr(backup_place.os.path, "splitdrive", lambda p: ("C:", p))
    monkeypatch.setattr(
        storage_volumes,
        "detect_local_volumes",
        lambda: [vol("C:\\", 50), vol("D:\\", 10), vol("E:\\", 90)],
    )
    monkeypatch.setattr(
        backup_place, "detect_cloud_sync_folders", lambda: [{"name": "OneDrive", "path": "x"}]
    )
    out = backup_place.suggest_backup_places()
    assert [d["path"] for d in out["drives"]] == ["E:\\", "D:\\"]
    assert out["cloud_folders"][0]["name"] == "OneDrive"


# ------------------------------------------------------------------ secret store + restic setup
def test_secret_store_roundtrip_with_mocked_dpapi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secret_store, "_is_windows", lambda: True)
    monkeypatch.setattr(secret_store, "_protect", lambda b: b"ENC:" + b[::-1])
    monkeypatch.setattr(secret_store, "_unprotect", lambda b: b[4:][::-1])
    assert secret_store.read_secret("restic_password", base=tmp_path) is None
    path = secret_store.store_secret("restic_password", "my-key", base=tmp_path)
    assert b"my-key" not in path.read_bytes()
    assert secret_store.read_secret("restic_password", base=tmp_path) == "my-key"
    assert secret_store.has_secret("restic_password", base=tmp_path)
    with pytest.raises(secret_store.SecretStoreError):
        secret_store.store_secret("../evil", "x", base=tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_secret_store_posix_file_is_private(tmp_path: Path) -> None:
    path = secret_store.store_secret("restic_password", "k", base=tmp_path)
    assert (path.stat().st_mode & 0o777) == 0o600


def test_restic_setup_passes_the_password_only_in_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    stored: dict[str, str] = {}
    monkeypatch.setattr(backup_runner.shutil, "which", lambda n: "/bin/restic")
    monkeypatch.setattr(backup_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(long_run, "run", fake_run)
    monkeypatch.setattr(backup_runner, "store_secret", lambda n, v: stored.update({n: v}))
    res = backup_runner.setup_restic(str(tmp_path), INSTALL)
    key = res["recovery_key"]
    assert res["status"] == "ok" and res["repository"].endswith("solid-engine-restic")
    parts = key.split("-")
    assert len(parts) == 6 and all(len(p) == 5 for p in parts)
    assert seen["env"]["RESTIC_PASSWORD"] == key and stored["restic_password"] == key
    assert key not in " ".join(seen["cmd"]) and seen["cmd"][-1] == "init"


def test_restic_setup_failure_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_runner.shutil, "which", lambda n: "/bin/restic")
    monkeypatch.setattr(
        backup_runner.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="no"),
    )
    monkeypatch.setattr(backup_runner, "store_secret", lambda n, v: pytest.fail("stored"))
    assert backup_runner.setup_restic(str(tmp_path), INSTALL)["status"] == "failed"


def test_restic_env_uses_the_stored_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_runner.settings, "restic_password_file", None)
    monkeypatch.delenv("RESTIC_PASSWORD", raising=False)
    monkeypatch.setattr(backup_runner, "read_secret", lambda n: "stored-key")
    assert backup_runner.build_restic_env()["RESTIC_PASSWORD"] == "stored-key"


# ------------------------------------------------------------------ add-ons
def test_restic_and_rclone_addons_install_with_winget(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    present = {"restic": False}

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        ran.append(cmd)
        present["restic"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(addons.sys, "platform", "win32")
    monkeypatch.setattr(addons.subprocess, "run", fake_run)
    monkeypatch.setattr(addons.shutil, "which", lambda n: "x" if present.get(n) else None)
    info = addons.describe("restic")
    assert info["ready"] is False and info["download_mb"] == 30
    assert addons.describe("rclone")["download_mb"] == 60
    addons._install("restic", lambda s: None)
    assert ran[0][:4] == ["winget", "install", "--id", "restic.restic"]
    assert addons.describe("restic")["ready"] is True


def test_addon_install_off_windows_explains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addons.sys, "platform", "linux")
    monkeypatch.setattr(addons.shutil, "which", lambda n: None)
    with pytest.raises(RuntimeError, match="package manager"):
        addons._install("rclone", lambda s: None)


# ------------------------------------------------------------------ private folders
@pytest.mark.usefixtures("no_sent_log")
async def test_private_folders_go_to_the_cloud_only_inside_restic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders = [
        {
            "name": "Taxes (watched folder)",
            "path": str(tmp_path),
            "slug": "t",
            "section": "roots",
            "private": True,
        },
        {
            "name": "Atlas",
            "path": str(tmp_path),
            "slug": "a",
            "section": "projects",
            "private": False,
        },
    ]

    async def fake_collect(db: Any) -> list[dict[str, Any]]:
        return folders

    monkeypatch.setattr(backup_runner, "collect_backup_folders", fake_collect)
    monkeypatch.setattr(backup_runner, "is_cloud_target", lambda t: True)

    # With restic everything (private included) goes into the encrypted repository.
    paths: list[Any] = []
    monkeypatch.setattr(
        backup_runner,
        "run_restic_backup",
        lambda p, repository=None, exclude_paths=None: (
            paths.extend(p) or {"status": "ok", "summary": {}}
        ),
    )
    monkeypatch.setattr(backup_runner, "effective_restic_repository", lambda t, install: "repo")
    report: dict[str, Any] = {"projects": {}, "method": {"reason": None}}
    await backup_runner._backup_folders(AsyncMock(), report, "gdrive:B", "restic", install=INSTALL)
    assert len(paths) == 2 and len(report["projects"]) == 2


async def test_full_cycle_records_an_incident_on_verification_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_backup_folders(
        db: Any, report: dict[str, Any], target: str, method: str, **_kw: Any
    ) -> None:
        report["projects"]["Atlas"] = {
            "status": "ok",
            "verification": {"ok": False, "mismatches": [{"file": "a", "problem": "missing"}]},
        }

    incidents: list[dict[str, Any]] = []

    async def fake_incident(**kw: Any) -> dict[str, Any]:
        incidents.append(kw)
        return {}

    class DB:
        def add(self, row: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

    monkeypatch.setattr(backup_runner, "_backup_folders", fake_backup_folders)
    monkeypatch.setattr(backup_runner, "record_incident", fake_incident)
    monkeypatch.setattr(
        backup_runner, "backup_profile", lambda t: {"robocopy": True, "windows": True}
    )
    report = await backup_runner._run_cycle(DB(), "D:\\B", False, True, 14)  # type: ignore[arg-type]
    assert report["status"] == "partial"
    assert incidents[0]["error_code"] == "BACKUP_VERIFY_MISMATCH"


async def test_unverified_dump_records_an_incident(monkeypatch: pytest.MonkeyPatch) -> None:
    incidents: list[dict[str, Any]] = []

    async def fake_incident(**kw: Any) -> dict[str, Any]:
        incidents.append(kw)
        return {}

    class DB:
        def add(self, row: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

    monkeypatch.setattr(
        backup_runner,
        "backup_postgres_db",
        lambda *a, **k: {"status": "warning", "verify_detail": "bad"},
    )
    monkeypatch.setattr(backup_runner, "record_incident", fake_incident)
    monkeypatch.setattr(backup_runner, "backup_profile", lambda t: {})
    await backup_runner._run_cycle(DB(), "D:\\B", True, False, 14)  # type: ignore[arg-type]
    assert incidents[0]["error_code"] == "BACKUP_DB_DUMP_UNVERIFIED"


# ------------------------------------------------------------------ skipped subfolders
def test_subfolder_levels_split_into_left_out_and_set_back_in() -> None:
    excluded, back_in = backup_runner.split_subfolder_levels(
        {
            "Games": "skip",
            "Installers": "list",
            "Games/Saves": "full",  # set back in inside a skipped folder
            "Games/Saves/Cache": "skip",
            "Games/Saves/Cache/Keep": "read",
            "Photos": "read",  # not below anything skipped: nothing to do
            "Photos/Raw/Big": "full",
        }
    )
    assert excluded == ["Games", "Games/Saves/Cache", "Installers"]
    assert back_in == ["Games/Saves", "Games/Saves/Cache/Keep"]


def test_copies_leave_out_skipped_subfolders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "Docs"
    (src / "Games").mkdir(parents=True)
    (src / "Games" / "big.bin").write_bytes(b"x" * 10)
    (src / "letter.txt").write_text("hello", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        calls.append(cmd)
        if cmd[0] == "robocopy":  # copy only what robocopy would copy
            dest = Path(cmd[2])
            (dest / "letter.txt").write_bytes((src / "letter.txt").read_bytes())
            os.utime(dest / "letter.txt", (os.stat(src / "letter.txt").st_mtime,) * 2)
        return SimpleNamespace(returncode=1 if cmd[0] == "robocopy" else 0, stdout="", stderr="")

    monkeypatch.setattr(backup_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(long_run, "run", fake_run)
    res = backup_runner.mirror_project_folder(
        src, str(tmp_path / "Backup"), "docs", method="robocopy", exclude=["Games"]
    )
    assert str(src / "Games") in calls[0]
    assert res["verification"]["ok"] is True  # the skipped folder is not reported missing

    backup_runner.mirror_project_folder(
        src, str(tmp_path / "B2"), "docs", method="rsync", exclude=["Games"]
    )
    assert calls[-1][calls[-1].index("/Games/") - 1] == "--exclude"


def test_restic_opens_up_a_skipped_folder_only_on_the_way_to_one_set_back_in(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Root"
    for sub in ("Games/Saves", "Games/Mods", "Installers"):
        (root / sub).mkdir(parents=True)
    (root / "Games" / "setup.exe").write_bytes(b"x")
    paths = backup_runner.restic_exclude_paths(root, ["Games", "Installers"], ["Games/Saves"])
    assert sorted(paths) == sorted(
        [str(root / "Games" / "Mods"), str(root / "Games" / "setup.exe"), str(root / "Installers")]
    )


async def test_restic_backup_skips_settings_and_does_not_repeat_folders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def fake_restic(paths: list[str], **kw: Any) -> dict[str, Any]:
        seen.update(paths=paths, **kw)
        return {"status": "ok"}

    monkeypatch.setattr(backup_runner, "run_restic_backup", fake_restic)
    folders = [
        {"path": str(tmp_path), "exclude": ["Games"], "back_in": []},
        {"path": str(tmp_path / "Games" / "Saves"), "within_root": True, "exclude": []},
        {"path": str(tmp_path / "Project")},
    ]
    await backup_runner.restic_backup_folders(folders, "D:\\repo")
    assert seen["paths"] == [str(tmp_path), str(tmp_path / "Project")]
    assert seen["exclude_paths"] == [str(tmp_path / "Games")]


async def test_a_left_out_folder_inside_a_skipped_subfolder_stays_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def fake_restic(paths: list[str], **kw: Any) -> dict[str, Any]:
        seen.update(paths=paths, **kw)
        return {"status": "ok"}

    monkeypatch.setattr(backup_runner, "run_restic_backup", fake_restic)
    inner = tmp_path / "Games" / "Saves"
    inner.mkdir(parents=True)
    folders = [
        {"path": str(tmp_path), "exclude": ["Games"], "back_in": []},
        {"path": str(inner), "name": "Saves", "left_out": "made-up reason"},
    ]
    result = await backup_runner.restic_backup_folders(folders, "D:\\repo")
    assert seen["paths"] == [str(tmp_path)]
    assert seen["exclude_paths"] == [str(tmp_path / "Games")]
    assert result["missing_folders"] == ["Saves"]


# ------------------------------------------------------------------ one run at a time
class _FakeRedis:
    store: ClassVar[dict[str, str]] = {}

    @classmethod
    def from_url(cls, *a: Any, **kw: Any) -> _FakeRedis:
        return cls()

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def exists(self, key: str) -> int:
        return int(key in self.store)

    async def eval(self, script: str, n: int, key: str, token: str) -> int:
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    async def aclose(self) -> None:
        return None


async def test_a_run_in_the_other_process_blocks_this_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeRedis.store = {}
    monkeypatch.setattr(backup_runner, "Redis", _FakeRedis)
    assert await backup_runner.backup_running() is False

    async with backup_runner.backup_run_slot():
        assert await backup_runner.backup_running() is True
    assert _FakeRedis.store == {}  # released

    _FakeRedis.store[backup_runner.BACKUP_RUNNING_KEY] = "worker-run"  # the worker is backing up
    assert await backup_runner.backup_running() is True
    with pytest.raises(backup_runner.BackupBusy):
        async with backup_runner.backup_run_slot():
            pass
    assert _FakeRedis.store[backup_runner.BACKUP_RUNNING_KEY] == "worker-run"  # not ours to free
    from app.modules.backups import routes as backup_routes

    with pytest.raises(HTTPException) as said:  # what the owner reads, also after a cut-off run
        await backup_routes.trigger_backup_now(object(), object())  # type: ignore[arg-type]
    assert said.value.status_code == 409
    assert said.value.detail == (
        "A backup is already running. If the app was stopped in the middle of one, "
        "this clears by itself within 10 minutes."
    )

    async def no_target(db: Any) -> str:
        return "D:\\Backups"

    async def keep(db: Any) -> int:
        return 14

    monkeypatch.setattr(backup_runner, "get_backup_target", no_target)
    monkeypatch.setattr(backup_runner, "get_keep_db_copies", keep)
    busy = await backup_runner.run_full_backup_cycle(object())  # type: ignore[arg-type]
    assert busy["status"] == "busy"


async def test_without_redis_the_process_lock_still_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down:
        @staticmethod
        def from_url(*a: Any, **kw: Any) -> Any:
            raise ConnectionError("redis down")

    monkeypatch.setattr(backup_runner, "Redis", Down)
    async with backup_runner.backup_run_slot():
        assert await backup_runner.backup_running() is True
        with pytest.raises(backup_runner.BackupBusy):
            async with backup_runner.backup_run_slot():
                pass
    assert await backup_runner.backup_running() is False


async def test_a_busy_scheduled_run_keeps_its_slot_for_the_next_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.backups import schedules as backup_schedules

    now = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)
    before = now - timedelta(days=1)
    sched = SimpleNamespace(
        name="Nightly",
        kind="full_backup",
        cadence=backup_schedules.BackupCadence.DAILY,
        hour=2,
        minute=0,
        weekday=None,
        last_run_at=before,
        last_status=None,
        enabled=True,
    )

    class DB:
        async def scalars(self, q: Any) -> Any:
            return SimpleNamespace(all=lambda: [sched])

        async def commit(self) -> None:
            return None

    async def clear(db: Any) -> None:
        return None

    async def busy(db: Any, kind: Any) -> dict[str, Any]:
        return {"status": "busy", "error": backup_runner.BUSY_MESSAGE}

    async def idle() -> bool:
        return False

    monkeypatch.setattr(backup_schedules, "check_guard", clear)
    monkeypatch.setattr(backup_schedules, "backup_running", idle)
    monkeypatch.setattr(backup_schedules, "is_due", lambda s, n: True)
    monkeypatch.setattr(backup_schedules, "run_backup_kind", busy)
    ran = await backup_schedules.run_due_schedules(DB(), now)  # type: ignore[arg-type]
    assert ran == [{"schedule": "Nightly", "status": "deferred", "reason": "busy"}]
    assert sched.last_run_at == before


@pytest.mark.parametrize("case", ["unverified dump", "no copy tool", "missing folder"])
async def test_a_backup_that_left_something_out_is_not_ok(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def fake_backup_folders(db: Any, report: dict, *a: Any, **k: Any) -> None:
        if case == "no copy tool":
            report["folders_note"] = "No copy tool was found."
        if case == "missing folder":
            report["projects"] = {"Photos": {"status": "skipped"}, "Work": {"status": "ok"}}

    async def fake_incident(**kw: Any) -> dict[str, Any]:
        return {}

    class DB:
        async def scalars(self, query: Any) -> Any:
            return SimpleNamespace(all=lambda: [])  # no watched folder

        def add(self, row: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

    dump = {"status": "warning" if case == "unverified dump" else "ok"}
    monkeypatch.setattr(backup_runner, "backup_postgres_db", lambda *a, **k: dict(dump))
    monkeypatch.setattr(backup_runner, "_backup_folders", fake_backup_folders)
    monkeypatch.setattr(backup_runner, "record_incident", fake_incident)
    monkeypatch.setattr(backup_runner, "backup_profile", lambda t: {})
    report = await backup_runner._run_cycle(DB(), "D:\\B", True, True, 14)  # type: ignore[arg-type]
    assert report["status"] == "partial"
    if case == "missing folder":
        assert report["reason"] == "Not backed up: Photos."
    if case == "no copy tool":
        assert report["reason"] == "Folders were not copied. No copy tool was found."


@pytest.mark.parametrize("watched", [["id"], []])
async def test_every_folder_left_out_by_choice_is_a_note(
    monkeypatch: pytest.MonkeyPatch, watched: list[str]
) -> None:
    async def no_folders(db: Any, report: dict, *a: Any, **k: Any) -> None:
        pass  # every watched folder is set to list only or skip, so there is nothing to copy

    class DB:
        async def scalars(self, query: Any) -> Any:
            return SimpleNamespace(all=lambda: watched)

        def add(self, row: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

    monkeypatch.setattr(backup_runner, "backup_postgres_db", lambda *a, **k: {"status": "ok"})
    monkeypatch.setattr(backup_runner, "_backup_folders", no_folders)
    monkeypatch.setattr(backup_runner, "backup_profile", lambda t: {})
    report = await backup_runner._run_cycle(DB(), "D:\\B", True, True, 14)  # type: ignore[arg-type]
    assert report["status"] == "ok"
    said = "No watched folder is in this backup." if watched else None
    assert report.get("reason") == said


async def test_a_snapshot_names_the_folder_it_could_not_find(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_runner, "run_restic_backup", lambda *a, **k: {"status": "ok"})
    folders = [
        {"name": "Here", "path": str(tmp_path)},
        {"name": "Unplugged", "path": str(tmp_path / "gone")},
    ]
    result = await backup_runner.restic_backup_folders(folders, "repo")
    assert result["missing_folders"] == ["Unplugged"]
    noted = backup_runner.note_missing_folders(result)
    assert noted["status"] == "partial" and "Unplugged" in noted["reason"]


async def test_a_copy_that_times_out_is_recorded_and_the_rest_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows: list[Any] = []

    async def folders(db: Any) -> list[dict[str, Any]]:
        return [{"name": n, "path": n, "slug": n, "section": "roots"} for n in ("Slow", "Quick")]

    def mirror(path: str, *a: Any, **k: Any) -> dict[str, Any]:
        if path == "Slow":
            raise subprocess.TimeoutExpired("robocopy", 600)
        return {"status": "ok"}

    async def fake_incident(**kw: Any) -> dict[str, Any]:
        return {}

    class DB:
        def add(self, row: Any) -> None:
            rows.append(row)

        async def commit(self) -> None:
            pass

    monkeypatch.setattr(backup_runner, "collect_backup_folders", folders)
    monkeypatch.setattr(backup_runner, "mirror_project_folder", mirror)
    monkeypatch.setattr(backup_runner, "record_incident", fake_incident)
    monkeypatch.setattr(
        backup_runner, "backup_profile", lambda t: {"robocopy": True, "windows": True}
    )
    report = await backup_runner._run_cycle(DB(), "D:\\B", False, True, 14)  # type: ignore[arg-type]
    assert report["status"] == "partial"
    assert [r["status"] for r in report["projects"].values()] == ["failed", "ok"]
    assert [r.action_type for r in rows] == ["BACKUP_SNAPSHOT"]


def test_a_failed_restore_test_is_not_listed_as_ok() -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(),
        action_type="RESTORE_TEST",
        created_at=datetime.now(UTC),
        dest_path=None,
        sha256_after=None,
        details={"passed": False, "checks": []},
    )
    assert backup_schedules.serialize_snapshot(row)["status"] == "failed"  # type: ignore[arg-type]
