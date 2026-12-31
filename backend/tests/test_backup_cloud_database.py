"""The database holds text read from private files, so it reaches a cloud backup place only encrypted.

Everything is mocked or inside tmp_path: no database, rclone or restic is run.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.backups import runner as backup_runner
from app.services import long_run
from app.services.backup_folder import Install

REMOTE = "gdrive:Backups"


INSTALL = Install("pc-1a2b3c")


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


class World:
    """A backup run with every outside program replaced, keeping a note of what was sent where."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.data = tmp_path / "data"
        self.synced = tmp_path / "OneDrive" / "Backups"
        self.drive = tmp_path / "usb" / "Backups"
        for folder in (self.data, self.synced, self.drive):
            folder.mkdir(parents=True)
        self.commands: list[list[str]] = []
        self.restic_paths: list[str] = []
        self.restic_status = "ok"
        self.restic_ready = False
        self.dumped_to: list[Path] = []
        self.incidents: list[dict[str, Any]] = []
        self.remote_dumps: list[str] = []

        monkeypatch.setattr(backup_runner, "data_root", lambda: self.data)
        monkeypatch.setattr(
            backup_runner,
            "detect_cloud_sync_folders",
            lambda *a, **k: [{"name": "OneDrive", "path": str(tmp_path / "OneDrive")}],
        )
        monkeypatch.setattr(backup_runner, "backup_postgres_db", self.dump)
        monkeypatch.setattr(backup_runner, "run_restic_backup", self.restic)
        monkeypatch.setattr(backup_runner, "effective_restic_repository", lambda t, install: "repo")
        monkeypatch.setattr(backup_runner, "record_incident", self.incident)
        monkeypatch.setattr(backup_runner, "collect_backup_folders", self.no_folders)
        monkeypatch.setattr(backup_runner, "backup_profile", self.profile)
        monkeypatch.setattr(backup_runner.shutil, "which", lambda name: f"/bin/{name}")
        monkeypatch.setattr(backup_runner.subprocess, "run", self.run)
        monkeypatch.setattr(long_run, "run", self.run)

    def profile(self, target: str | None = None) -> dict[str, Any]:
        return {"restic_ready": self.restic_ready, "rclone": True, "rsync": True}

    def dump(self, target_dir: str | Path, **_kw: Any) -> dict[str, Any]:
        folder = Path(target_dir) / "db_snapshots"
        folder.mkdir(parents=True, exist_ok=True)
        self.dumped_to.append(Path(target_dir))
        path = folder / "solid_engine_new.dump"
        path.write_bytes(b"database")
        path.with_suffix(".dump.sha256").write_text("h", encoding="utf-8")
        return {"status": "ok", "dump_path": str(path), "sha256": "h", "size_bytes": 8}

    def restic(self, paths: list[Any], **_kw: Any) -> dict[str, Any]:
        self.restic_paths.extend(str(p) for p in paths)
        return {"status": self.restic_status, "summary": {}}

    def run(self, cmd: list[str], **_kw: Any) -> Any:
        self.commands.append(cmd)
        top = cmd[:2] == ["rclone", "lsf"] and INSTALL.folder not in " ".join(cmd)
        listing = "\n".join(self.remote_dumps) if top else ""  # none in this computer's folder
        return SimpleNamespace(returncode=0, stdout=listing, stderr="")

    async def incident(self, **kw: Any) -> dict[str, Any]:
        self.incidents.append(kw)
        return {}

    async def no_folders(self, db: Any) -> list[dict[str, Any]]:
        return []

    def codes(self) -> list[str]:
        return [i["error_code"] for i in self.incidents]

    async def cycle(self, target: str | Path) -> dict[str, Any]:
        class Rows:
            def all(self) -> list[dict[str, Any]]:
                return []  # no earlier backups recorded

        class DB:
            async def scalars(self, _query: Any) -> Rows:
                return Rows()

            def add(self, row: Any) -> None:
                pass

            async def commit(self) -> None:
                pass

        return await backup_runner._run_cycle(DB(), str(target), True, True, 14)  # type: ignore[arg-type]

    def sent_by_rclone(self) -> list[list[str]]:
        return [c for c in self.commands if c[0] == "rclone" and c[1] in ("copy", "sync", "move")]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def cloud_place(world: World, kind: str) -> str:
    return REMOTE if kind == "remote" else str(world.synced)


@pytest.mark.parametrize("kind", ["remote", "synced"])
async def test_cloud_without_restic_keeps_the_database_on_this_computer(
    world: World, kind: str
) -> None:
    report = await world.cycle(cloud_place(world, kind))

    assert world.dumped_to == [world.data]
    assert not (world.synced / "db_snapshots").exists() and not world.sent_by_rclone()
    database = report["database"]
    assert database["sent"] is False and Path(database["dump_path"]).exists()
    assert "not encrypted" in database["not_sent_reason"]
    assert report["status"] == "partial" and report["reason"] == backup_runner.CLOUD_NEEDS_RESTIC
    assert "BACKUP_DB_NOT_SENT" in world.codes()


@pytest.mark.parametrize("kind", ["remote", "synced"])
async def test_cloud_with_restic_sends_the_database_only_encrypted(world: World, kind: str) -> None:
    world.restic_ready = True

    report = await world.cycle(cloud_place(world, kind))

    dump = world.data / "db_snapshots" / "solid_engine_new.dump"
    assert world.dumped_to == [world.data]
    assert str(dump.resolve()) in world.restic_paths or str(dump) in world.restic_paths
    assert not (world.synced / "db_snapshots").exists() and not world.sent_by_rclone()
    assert report["database"]["sent"] is True and report["database"]["stored_in"] == "restic"
    assert report["status"] == "ok" and "BACKUP_DB_NOT_SENT" not in world.codes()


async def test_a_failed_encrypted_backup_is_not_reported_as_sent(world: World) -> None:
    world.restic_ready = True
    world.restic_status = "failed"

    report = await world.cycle(REMOTE)

    assert report["database"]["sent"] is False and report["status"] == "partial"
    assert not world.sent_by_rclone() and "BACKUP_DB_NOT_SENT" in world.codes()


@pytest.mark.parametrize("restic_ready", [False, True])
async def test_a_local_drive_is_unchanged(world: World, restic_ready: bool) -> None:
    world.restic_ready = restic_ready

    report = await world.cycle(world.drive)

    assert world.dumped_to == [world.drive / INSTALL.folder]  # its own folder
    assert "sent" not in report["database"] and report["status"] == "ok"
    assert not any("solid_engine_new" in p for p in world.restic_paths)
    assert not report.get("plain_dumps_in_cloud")


@pytest.mark.parametrize("restic_ready", [False, True])
async def test_old_plain_copies_in_a_synced_folder_are_reported_and_kept(
    world: World, restic_ready: bool
) -> None:
    world.restic_ready = restic_ready
    old = world.synced / "db_snapshots" / "solid_engine_2026-01-01.dump"
    old.parent.mkdir()
    old.write_bytes(b"plain")

    report = await world.cycle(world.synced)

    assert old.read_bytes() == b"plain"
    assert report["plain_dumps_in_cloud"] == 1
    assert "BACKUP_PLAIN_COPIES_IN_CLOUD" in world.codes()


async def test_old_plain_copies_on_a_remote_are_reported_and_kept(world: World) -> None:
    world.remote_dumps = ["solid_engine_a.dump", "solid_engine_b.dump"]

    report = await world.cycle(REMOTE)

    assert report["plain_dumps_in_cloud"] == 2
    assert "BACKUP_PLAIN_COPIES_IN_CLOUD" in world.codes()
    assert not [c for c in world.commands if c[1] in ("delete", "purge", "deletefile", "sync")]


def test_size_report_for_a_cloud_place_counts_the_copies_on_this_computer(world: World) -> None:
    world.dump(world.data)
    old = world.synced / "db_snapshots" / "solid_engine_2026-01-01.dump"
    old.parent.mkdir()
    old.write_bytes(b"plain")

    sizes = backup_runner.measure_backup_size(str(world.synced), "rsync", None, INSTALL)

    assert sizes["database"] == {"count": 1, "bytes": 8, "on_this_computer": True}
    assert sizes["plain_dumps_in_cloud"] == 1


def test_the_backups_page_is_told_why_the_database_stays_here(world: World) -> None:
    note = backup_runner.cloud_warning(REMOTE, "off", {})
    assert note and "not encrypted" in note
    assert backup_runner.cloud_warning(str(world.drive), "rsync", {}) is None
    assert backup_runner.cloud_warning(REMOTE, "restic", {}) is None
    failed = {"database": {"sent": False, "not_sent_reason": "The encrypted backup failed."}}
    assert backup_runner.cloud_warning(REMOTE, "restic", failed) == "The encrypted backup failed."
