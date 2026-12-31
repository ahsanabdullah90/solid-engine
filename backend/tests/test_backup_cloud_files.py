"""Nothing reaches a cloud place unencrypted: not files, not by any route, not through a synced folder.

Everything is mocked or inside tmp_path: no rclone, restic or copy program is run.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.backups import runner as backup_runner
from app.modules.backups.runner import choose_backup_method, is_cloud_target
from app.modules.system_check import check as system_check
from app.services import data_move, long_run, storage_places
from app.services.backup_folder import Install
from app.services.storage_places import cloud_folder_name, detect_cloud_sync_folders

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


@pytest.fixture
def synced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    place = tmp_path / "OneDrive" / "Backups"
    place.mkdir(parents=True)
    monkeypatch.setattr(
        backup_runner,
        "detect_cloud_sync_folders",
        lambda *a, **k: [{"name": "OneDrive", "path": str(tmp_path / "OneDrive")}],
    )
    return place


class Run:
    """One backup run with watched folders, keeping a note of every program started."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.commands: list[list[str]] = []
        self.incidents: list[str] = []
        self.messages: list[str] = []
        self.remote_listing: dict[str, str] = {}
        self.history: list[dict[str, Any]] = []  # details of earlier BACKUP_SNAPSHOT rows
        source = tmp_path / "taxes"
        source.mkdir()
        (source / "salary.txt").write_text("private", encoding="utf-8")
        folders = [
            {
                "name": "Atlas",
                "path": str(source),
                "slug": "atlas",
                "section": "projects",
                "private": False,
            }
        ]

        async def collect(db: Any) -> list[dict[str, Any]]:
            return folders

        async def incident(**kw: Any) -> dict[str, Any]:
            self.incidents.append(kw["error_code"])
            self.messages.append(kw["message"])
            return {}

        def run(cmd: list[str], **_kw: Any) -> Any:
            self.commands.append(cmd)
            out = self.remote_listing.get(cmd[2], "") if cmd[:2] == ["rclone", "lsf"] else ""
            return SimpleNamespace(returncode=0, stdout=out, stderr="")

        def dump(target_dir: str | Path, **_kw: Any) -> dict[str, Any]:
            return {"status": "ok", "dump_path": str(tmp_path / "x.dump"), "sha256": "h"}

        monkeypatch.setattr(backup_runner, "collect_backup_folders", collect)
        monkeypatch.setattr(backup_runner, "record_incident", incident)
        monkeypatch.setattr(backup_runner, "backup_postgres_db", dump)
        monkeypatch.setattr(backup_runner, "data_root", lambda: tmp_path / "data")
        monkeypatch.setattr(backup_runner.subprocess, "run", run)
        monkeypatch.setattr(long_run, "run", run)
        monkeypatch.setattr(backup_runner.shutil, "which", lambda name: f"/bin/{name}")
        monkeypatch.setattr(
            backup_runner,
            "backup_profile",
            lambda t=None: {"rclone": True, "rsync": True, "robocopy": True, "windows": True},
        )

    def recorded(self, *dests: str) -> None:
        """An earlier backup that wrote plain folder copies to these places."""
        projects = {
            f"p{n}": {"status": "ok", "tool": "rsync", "dest": d} for n, d in enumerate(dests)
        }
        self.history.append({"projects": projects})

    async def cycle(self, target: str | Path) -> dict[str, Any]:
        history = self.history

        class Rows:
            def all(self) -> list[dict[str, Any]]:
                return history

        class DB:
            async def scalars(self, _query: Any) -> Rows:
                return Rows()

            def add(self, row: Any) -> None:
                pass

            async def commit(self) -> None:
                pass

        return await backup_runner._run_cycle(DB(), str(target), True, True, 14)  # type: ignore[arg-type]

    def copies(self) -> list[list[str]]:
        return [
            c
            for c in self.commands
            if c[0] in ("robocopy", "rsync") or (c[0] == "rclone" and c[1] in ("copy", "sync"))
        ]


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    return Run(tmp_path, monkeypatch)


# ------------------------------------------------------------------ no unencrypted route
@pytest.mark.parametrize("profile", [{"rclone": True}, {"rsync": True, "robocopy": True}])
def test_a_cloud_place_without_restic_has_no_copy_method(
    synced: Path, profile: dict[str, Any]
) -> None:
    for target in (REMOTE, str(synced)):
        method = choose_backup_method({**profile, "windows": True}, target)
        assert method["method"] == "off" and "restic" in method["reason"]


def test_a_local_drive_still_uses_the_plain_copy(synced: Path, tmp_path: Path) -> None:
    profile = {"rsync": True, "windows": False}
    assert choose_backup_method(profile, str(tmp_path / "usb"))["method"] == "rsync"


@pytest.mark.parametrize("kind", ["remote", "synced"])
async def test_no_files_go_to_a_cloud_place_without_restic(
    run: Run, synced: Path, kind: str
) -> None:
    report = await run.cycle(REMOTE if kind == "remote" else synced)

    assert not run.copies() and not (synced / "projects").exists()
    assert report["projects"] == {}
    assert report["status"] == "partial" and "Install" in report["reason"]
    assert "BACKUP_FILES_NOT_SENT" in run.incidents


@pytest.mark.parametrize("method", [None, "robocopy", "rsync", "rclone_copy"])
def test_the_copy_function_itself_refuses_a_cloud_place(
    run: Run, synced: Path, tmp_path: Path, method: str | None
) -> None:
    for target in (REMOTE, str(synced)):
        result = backup_runner.mirror_project_folder(
            tmp_path / "taxes", target, "atlas", method=method
        )
        assert result["status"] == "skipped" and "restic" in result["reason"]
    assert not run.commands and not (synced / "projects").exists()


async def test_older_plain_copies_in_a_synced_folder_are_reported_and_kept(
    run: Run, synced: Path
) -> None:
    copy = synced / "roots" / "taxes-1a2b"
    old = copy / "salary.txt"
    copy.mkdir(parents=True)
    old.write_text("private", encoding="utf-8")
    dumps = synced / "db_snapshots"
    dumps.mkdir()
    (dumps / "solid_engine_2026-01-01.dump").write_bytes(b"plain")
    run.recorded(str(copy))

    report = await run.cycle(synced)

    assert old.exists()
    assert report["plain_copies_in_cloud"] == [str(dumps), str(copy)]
    assert "BACKUP_PLAIN_COPIES_IN_CLOUD" in run.incidents
    assert str(copy) in run.messages[-1] and "look inside" in run.messages[-1].lower()


async def test_the_owners_own_folders_are_never_called_backup_copies(
    run: Run, synced: Path, tmp_path: Path
) -> None:
    # The backup place is the top of a cloud drive that already holds the owner's own folders.
    for own in ("Projects", "projects", "roots", "db_snapshots"):
        (synced / own).mkdir(exist_ok=True)
        (synced / own / "my work.txt").write_text("mine", encoding="utf-8")
    run.recorded(str(tmp_path / "usb" / "projects" / "atlas"))  # a copy made somewhere else

    report = await run.cycle(synced)

    assert report["plain_copies_in_cloud"] == []
    assert "BACKUP_PLAIN_COPIES_IN_CLOUD" not in run.incidents


async def test_older_plain_copies_on_a_remote_are_reported_and_kept(run: Run) -> None:
    run.recorded(f"{REMOTE}/roots/taxes-1a2b", "other:Backups/projects/x")
    run.remote_listing = {
        f"{REMOTE}/db_snapshots": "solid_engine_2026-01-01.dump\n",
        f"{REMOTE}/roots/taxes-1a2b": "salary.txt\n",
        f"{REMOTE}/projects": "the owner's own folder\n",
    }

    report = await run.cycle(REMOTE)

    assert report["plain_copies_in_cloud"] == [
        f"{REMOTE}/db_snapshots",
        f"{REMOTE}/roots/taxes-1a2b",
    ]
    assert not [c for c in run.commands if c[1] in ("delete", "purge", "deletefile", "sync")]


# ------------------------------------------------------------------ recognising cloud folders
def test_more_cloud_drives_are_recognised(tmp_path: Path) -> None:
    home = tmp_path / "home"
    drive = tmp_path / "H-drive"
    custom = tmp_path / "elsewhere" / "Work files"
    appdata = home / "AppData" / "Local"
    for folder in (
        home / "iCloudDrive",
        home / "Box",
        home / "OneDrive - Company",
        drive / "My Drive",
        custom,
        appdata / "Dropbox",
    ):
        folder.mkdir(parents=True)
    (appdata / "Dropbox" / "info.json").write_text(
        json.dumps({"business": {"path": str(custom)}}), encoding="utf-8"
    )

    found = detect_cloud_sync_folders(env={"LOCALAPPDATA": str(appdata)}, home=home, drives=[drive])

    for place in (
        home / "iCloudDrive",
        home / "Box",
        home / "OneDrive - Company",
        drive / "My Drive",
        drive / "Shared drives" / "Team",
        custom,
    ):
        assert is_cloud_target(str(place / "Backups"), found), place
    assert not is_cloud_target(str(tmp_path / "usb" / "Backups"), found)


@pytest.mark.parametrize(
    "parts",
    [
        ("My Drive", "Backups"),
        ("Google Drive",),
        ("Dropbox (Company)", "x"),
        ("OneDrive - Personal",),
        ("iCloud Drive",),
        ("Box Sync",),
    ],
)
def test_a_folder_that_looks_like_a_cloud_drive_counts_as_one(
    tmp_path: Path, parts: tuple[str, ...]
) -> None:
    assert cloud_folder_name(tmp_path.joinpath(*parts), folders=[])


def test_an_ordinary_folder_is_not_a_cloud_drive(tmp_path: Path) -> None:
    for name in ("Backups", "Boxes", "Drive", "onedrive-export.old"):
        assert cloud_folder_name(tmp_path / name, folders=[]) is None


# ------------------------------------------------------------------ detection stays quick
def test_network_drives_are_not_searched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drive = tmp_path / "Z-drive"
    (drive / "My Drive").mkdir(parents=True)
    monkeypatch.setattr(storage_places, "_is_network_drive", lambda path: path == drive)

    found = detect_cloud_sync_folders(env={}, home=tmp_path / "home", drives=[drive])

    assert str(drive) not in [f["path"] for f in found]


def test_detection_is_remembered_briefly_and_a_backup_looks_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[int] = []
    monkeypatch.setattr(storage_places, "_find_cloud_folders", lambda *a: looked.append(1) or [])
    storage_places.forget_cloud_folders()

    detect_cloud_sync_folders()
    detect_cloud_sync_folders()
    assert len(looked) == 1

    now = storage_places.time.monotonic()
    monkeypatch.setattr(storage_places.time, "monotonic", lambda: now + 61)
    detect_cloud_sync_folders()
    assert len(looked) == 2


async def test_a_backup_run_looks_for_cloud_folders_again(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = tmp_path / "place"
    place.mkdir()
    monkeypatch.setattr(storage_places, "_find_cloud_folders", lambda *a: [])
    storage_places.forget_cloud_folders()
    assert not is_cloud_target(str(place))  # remembered: not a cloud folder
    monkeypatch.setattr(
        storage_places,
        "_find_cloud_folders",
        lambda *a: [{"name": "OneDrive", "path": str(place)}],  # sync was switched on since
    )

    report = await run.cycle(place)

    assert not run.copies() and report["status"] == "partial"
    storage_places.forget_cloud_folders()


async def test_the_startup_check_runs_off_the_event_loop_and_cannot_fail_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    threads: list[int] = []

    def broken() -> list[dict[str, str]]:
        threads.append(threading.get_ident())
        raise OSError("drive not answering")

    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", broken)

    await data_move.report_synced_data_folder()

    assert threads and threads[0] != threading.get_ident()


# ------------------------------------------------------------------ the database folder itself
async def test_a_synced_database_folder_raises_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import local_runtime

    incidents: list[dict[str, Any]] = []

    async def incident(**kw: Any) -> dict[str, Any]:
        incidents.append(kw)
        return {}

    monkeypatch.setattr(data_move, "record_incident", incident)
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(local_runtime, "data_root", lambda: tmp_path / "plain")
    await data_move.report_synced_data_folder()
    assert not incidents

    monkeypatch.setattr(local_runtime, "data_root", lambda: tmp_path / "OneDrive" / "app")
    await data_move.report_synced_data_folder()
    assert incidents[0]["error_code"] == "DATA_FOLDER_SYNCED"
    assert "DATA_DIR" in incidents[0]["message"]
    assert not (tmp_path / "OneDrive").exists()  # nothing is moved or made


def test_system_check_warns_about_a_synced_database_folder() -> None:
    profile = system_check.SystemProfile(
        os_name="Windows 11", cpu_threads=8, ram_gb=16.0, data_synced_by="OneDrive"
    )
    report = system_check.build_report(profile)

    database = next(m for m in report["modules"] if m["key"] == "database")
    assert database["level"] == "reduced" and "DATA_DIR" in " ".join(database["improve"])
    first = report["recommendations"][0]
    assert first["id"] == "database_synced" and "unencrypted" in first["detail"]
