"""Workload control: folder levels, built-in caps and the background-work guard."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import workload
from app.services.workload import (
    WorkLevel,
    WorkloadSettings,
    blocked_reason,
    describe_reason,
    file_level,
    folder_level,
    is_system_path,
    normalize_folder_key,
    watches_live,
)
from app.watcher.daemon import DebouncedRootHandler
from app.watcher.reconciler import _walk_root_files


@pytest.fixture
def protect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "protect_system_folders", True)


@pytest.mark.skipif(os.name != "nt", reason="Windows folder names")
@pytest.mark.parametrize(
    ("path", "system"),
    [
        (r"C:\Windows\System32", True),
        (r"D:\Program Files\Some App\data", True),
        (r"C:\Program Files (x86)\Game", True),
        (r"C:\ProgramData\Vendor", True),
        (r"C:\Users\Someone\AppData\Local\Cache", True),
        (r"E:\SteamLibrary\steamapps\common", True),
        (r"C:\Users\Someone\Documents", False),
        (r"D:\Projects\windows-notes", False),
        ("C:\\", False),
    ],
)
def test_windows_and_program_folders_are_recognised(protect: None, path: str, system: bool) -> None:
    assert is_system_path(path) is system


@pytest.mark.skipif(os.name == "nt", reason="Linux and macOS folder names")
def test_posix_system_folders_are_recognised(protect: None) -> None:
    assert is_system_path("/usr/lib/python3")
    assert not is_system_path("/home/someone/Documents")


def test_the_cap_can_be_switched_off_for_tests() -> None:
    assert not is_system_path(r"C:\Windows" if os.name == "nt" else "/usr")


def test_closest_subfolder_setting_wins(tmp_path: Path) -> None:
    root = str(tmp_path)
    levels = {"Archive": "read", "Archive/Junk": "skip", "Apps": "list"}
    assert folder_level(root, "full", levels, tmp_path) == WorkLevel.FULL
    assert folder_level(root, "full", levels, tmp_path / "Docs") == WorkLevel.FULL
    assert folder_level(root, "full", levels, tmp_path / "Archive") == WorkLevel.READ
    assert folder_level(root, "full", levels, tmp_path / "Archive" / "2019") == WorkLevel.READ
    assert folder_level(root, "full", levels, tmp_path / "Archive" / "Junk" / "x") == WorkLevel.SKIP
    assert folder_level(root, "full", levels, tmp_path / "Apps") == WorkLevel.LIST
    assert folder_level(root, "full", levels, tmp_path / "ArchiveOld") == WorkLevel.FULL
    assert folder_level(root, "read", {}, tmp_path / "Docs") == WorkLevel.READ


def test_system_folders_are_capped_at_list_only(protect: None, tmp_path: Path) -> None:
    system = r"C:\Program Files" if os.name == "nt" else "/usr"
    assert folder_level(system, "full", {}, Path(system) / "App") == WorkLevel.LIST
    root = SimpleNamespace(root_path=system, processing_level="full", folder_levels={"App": "full"})
    assert not watches_live(root)


def test_program_files_and_very_large_files_are_listed_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "max_read_file_mb", 1)
    big = 2 * 1024 * 1024
    assert file_level(WorkLevel.FULL, Path("setup.EXE"), 10) == WorkLevel.LIST
    assert file_level(WorkLevel.FULL, Path("report.pdf"), big) == WorkLevel.LIST
    assert file_level(WorkLevel.FULL, Path("talk.mp4"), big) == WorkLevel.FULL  # first 30 min
    assert file_level(WorkLevel.READ, Path("notes.txt"), 10) == WorkLevel.READ
    assert file_level(WorkLevel.SKIP, Path("notes.txt"), 10) == WorkLevel.SKIP


def test_subfolders_are_stored_relative_to_the_watched_folder(tmp_path: Path) -> None:
    assert normalize_folder_key(str(tmp_path), str(tmp_path / "Old" / "Taxes")) == "Old/Taxes"
    assert normalize_folder_key(
        str(tmp_path), "Old\\Taxes" if os.name == "nt" else "Old/Taxes"
    ) == ("Old/Taxes")
    with pytest.raises(ValueError):
        normalize_folder_key(str(tmp_path / "Docs"), str(tmp_path / "Elsewhere"))
    with pytest.raises(ValueError):
        normalize_folder_key(str(tmp_path), str(tmp_path))


def test_only_folders_that_are_read_are_watched_live(tmp_path: Path) -> None:
    def root(level: str, overrides: dict[str, str]) -> SimpleNamespace:
        return SimpleNamespace(
            root_path=str(tmp_path), processing_level=level, folder_levels=overrides
        )

    assert watches_live(root("full", {}))
    assert watches_live(root("read", {}))
    assert not watches_live(root("list", {}))
    assert watches_live(root("list", {"Projects": "full"}))


def test_folder_walk_skips_skipped_folders_and_reports_levels(tmp_path: Path) -> None:
    for rel in ("a.txt", "Archive/old.txt", "Junk/x.txt"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x", encoding="utf-8")
    levels = {"Archive": "read", "Junk": "skip"}
    found, _ = _walk_root_files(
        tmp_path, [], False, lambda d: folder_level(str(tmp_path), "full", levels, d)
    )
    assert {p.name: lvl for p, lvl in found} == {"a.txt": WorkLevel.FULL, "old.txt": WorkLevel.READ}


def test_live_watcher_ignores_folders_that_are_only_listed(tmp_path: Path) -> None:
    pending: dict = {}

    class _Loop:
        def call_soon_threadsafe(self, fn, *args) -> None:
            fn(*args)

    handler = DebouncedRootHandler(
        "r1", tmp_path, [], _Loop(), pending,  # type: ignore[arg-type]
        processing_level="full", folder_levels={"Installers": "list"},
    )  # fmt: skip
    handler._record(str(tmp_path / "Installers" / "big.iso"), "upsert")
    handler._record(str(tmp_path / "Docs" / "letter.txt"), "upsert")
    assert [Path(p).name for _, p in pending] == ["letter.txt"]


def _ws(**kw: object) -> WorkloadSettings:
    base = {"paused": False, "schedule": "anytime", "approval_mode": "manual", "run_now_until": 0}
    return WorkloadSettings(**{**base, **kw})  # type: ignore[arg-type]


@pytest.fixture
def guard_on(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The guard with every sensor faked: plugged in, idle, quiet, daytime."""
    monkeypatch.setattr(settings, "workload_guard_enabled", True)
    state = {"battery": False, "idle": 3600.0, "cpu": 5.0, "night": False}
    monkeypatch.setattr(workload, "on_battery", lambda: state["battery"])
    monkeypatch.setattr(workload, "seconds_since_input", lambda: state["idle"])
    monkeypatch.setattr(workload, "others_cpu_percent", lambda _s=1.0: state["cpu"])
    monkeypatch.setattr(workload, "is_night", lambda now=None: state["night"])
    return state


def test_guard_waits_for_battery_use_schedule_and_busy_pc(guard_on: dict) -> None:
    assert blocked_reason(_ws()) is None
    assert blocked_reason(_ws(paused=True)) == "paused"

    guard_on["battery"] = True
    assert blocked_reason(_ws()) == "battery"
    guard_on["battery"] = False

    guard_on["idle"] = 20.0  # the user touched the mouse 20 s ago
    assert blocked_reason(_ws(schedule="idle")) == "in_use"
    assert blocked_reason(_ws(schedule="anytime")) is None
    guard_on["idle"] = 3600.0

    assert blocked_reason(_ws(schedule="night")) == "night"
    guard_on["night"] = True
    assert blocked_reason(_ws(schedule="night")) is None

    guard_on["cpu"] = 95.0
    assert blocked_reason(_ws()) == "busy"


def test_run_now_overrides_everything_but_a_pause(guard_on: dict) -> None:
    guard_on.update(battery=True, idle=1.0, cpu=99.0)
    soon = time.time() + 600
    assert blocked_reason(_ws(schedule="idle", run_now_until=soon)) is None
    assert blocked_reason(_ws(paused=True, run_now_until=soon)) == "paused"


def test_reasons_are_plain_words() -> None:
    assert describe_reason("in_use") == (
        "Waiting: you are using the PC. Work starts after 5 minutes without keyboard or mouse."
    )
    assert describe_reason("paused") == "Paused. Press Resume everything to go on."
    assert describe_reason(None) is None


def test_the_worker_can_lower_its_own_priority() -> None:
    import psutil

    me = psutil.Process()
    before = me.nice()
    try:
        workload.lower_process_priority()
        expected = psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else max(before, 10)
        assert me.nice() == expected
    finally:
        if os.name == "nt":
            me.nice(before)  # restore so the rest of the tests run at normal priority
            me.ionice(psutil.IOPRIO_NORMAL)
