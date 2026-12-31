"""A plain folder backup keeps what a new copy would replace."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.backups import earlier
from app.modules.backups import runner as backup_runner
from app.services import long_run

OLD = 1_600_000_000.0


class Copier:
    """robocopy as far as these tests need it: it copies what differs and obeys /XF."""

    def __init__(self) -> None:
        self.fails: set[str] = set()
        self.cut: BaseException | None = None

    def __call__(self, cmd: list[str], **_: Any) -> Any:
        if self.cut:
            raise self.cut
        src, dest = Path(cmd[1]), Path(cmd[2])
        left = set()
        if "/XF" in cmd:
            left = set(cmd[cmd.index("/XF") + 1 :])
        for path in src.rglob("*"):
            if not path.is_file() or str(path) in left or path.name in self.fails:
                continue
            copy = dest / path.relative_to(src)
            made = path.stat()
            if (
                copy.is_file()
                and copy.stat().st_size == made.st_size
                and copy.stat().st_mtime == made.st_mtime
            ):
                continue
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copy)
        return SimpleNamespace(returncode=8 if self.fails else 1, stdout="", stderr="")


@pytest.fixture
def copier(monkeypatch: pytest.MonkeyPatch) -> Copier:
    tool = Copier()
    monkeypatch.setattr(long_run, "run", tool)
    return tool


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    src, place = tmp_path / "Docs", tmp_path / "Stick"
    src.mkdir()
    place.mkdir()
    return src, place


def _write(path: Path, text: str, when: float = OLD) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (when, when))


def _back_up(src: Path, place: Path) -> dict[str, Any]:
    return backup_runner.mirror_project_folder(src, str(place), "docs", method="robocopy")


def _kept(place: Path) -> list[str]:
    held = place / "earlier"
    return sorted(
        p.read_text(encoding="utf-8")
        for p in held.rglob("*")
        if p.is_file() and p.parent.name != "pending"
    )


def test_what_a_new_copy_replaces_is_kept_every_time(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    copy = place / "projects" / "docs" / "sub" / "a.txt"
    _write(src / "sub" / "a.txt", "good words")
    _back_up(src, place)
    for later, text in ((100, "garbage!!!!!"), (200, "more garbage")):
        _write(src / "sub" / "a.txt", text, OLD + later)
        result = _back_up(src, place)
        assert result["status"] == "ok" and result["earlier"] == 1
    assert copy.read_text(encoding="utf-8") == "more garbage"
    assert _kept(place) == ["garbage!!!!!", "good words"]
    assert not list((place / "earlier" / "pending").iterdir())


def test_a_touched_file_or_a_shifted_clock_is_no_new_version(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    _write(src / "a.txt", "same")
    _back_up(src, place)
    os.utime(src / "a.txt", (OLD + 3600, OLD + 3600))
    result = _back_up(src, place)
    assert "earlier" not in result and not (place / "earlier").exists()


def test_a_file_that_gets_no_new_copy_goes_back(copier: Copier, folders: tuple[Path, Path]) -> None:
    src, place = folders
    _write(src / "a.txt", "first")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    copier.fails = {"a.txt"}  # open in another program
    result = _back_up(src, place)
    assert result["status"] == "failed" and "earlier" not in result  # nothing stayed aside
    assert (place / "projects" / "docs" / "a.txt").read_text(encoding="utf-8") == "first"
    assert _kept(place) == []


def test_a_tool_that_cannot_start_leaves_nothing_aside(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    _write(src / "a.txt", "first")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    copier.cut = OSError("cannot start")
    with pytest.raises(OSError, match="cannot start"):
        _back_up(src, place)
    assert (place / "projects" / "docs" / "a.txt").read_text(encoding="utf-8") == "first"


def test_more_names_than_a_command_holds_fails_and_puts_back(
    copier: Copier, folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = folders
    _write(src / "a.txt", "first")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    monkeypatch.setattr(earlier, "COMMAND_LIMIT", 10)
    result = _back_up(src, place)
    assert result["status"] == "failed" and "could not be kept" in result["error"]
    assert (place / "projects" / "docs" / "a.txt").read_text(encoding="utf-8") == "first"


def test_a_folder_that_holds_itself_is_left_out_and_named(folders: tuple[Path, Path]) -> None:
    src, place = folders
    _write(src / "sub" / "a.txt", "words")
    try:
        (src / "sub" / "back").symlink_to(src, target_is_directory=True)
    except OSError:
        pytest.skip("links need a right this account does not have")
    plan = earlier.look(src, place, method="robocopy", excluded=[], skipped=[])
    assert plan.left_folders == ["sub/back"] and plan.need == len("words")


def test_the_look_stops_when_the_app_closes(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = folders
    _write(src / "a.txt", "words")
    monkeypatch.setattr(long_run, "closing", lambda: True)
    with pytest.raises(long_run.Ended):
        earlier.look(src, place, method="robocopy", excluded=[], skipped=[])


@pytest.mark.parametrize("method", ["robocopy", "off"])
def test_the_size_keeps_its_reason_only_when_nothing_was_measured(
    folders: tuple[Path, Path], method: str
) -> None:
    _, place = folders
    install = SimpleNamespace(folder="install", top_repository="")
    if method == "off":
        _write(place / "install" / "earlier" / "x" / "a.txt", "old")

    files = backup_runner.measure_backup_size(str(place), method, None, install)["files"]  # type: ignore[arg-type]

    assert (files["reason"] is None) == (method == "robocopy")
    assert files.get("earlier_bytes") == (None if method == "robocopy" else 3)


def test_after_a_cut_run_the_next_one_puts_back_what_was_moved(
    copier: Copier, folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = folders
    _write(src / "a.txt", "first")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    copier.cut = KeyboardInterrupt()
    with monkeypatch.context() as cut, pytest.raises(KeyboardInterrupt):
        real = earlier.put_back
        done: list[int] = []  # as a power cut: nothing is tidied after the copy starts
        cut.setattr(earlier, "put_back", lambda *a: None if done else done.append(real(*a)))
        _back_up(src, place)
    assert not (place / "projects" / "docs" / "a.txt").exists()
    (src / "a.txt").unlink()  # gone from the PC, so nothing would copy it again

    copier.cut = None
    _back_up(src, place)

    assert (place / "projects" / "docs" / "a.txt").read_text(encoding="utf-8") == "first"


def test_a_half_copy_never_becomes_an_earlier_version(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    _write(src / "a.txt", "whole file")
    _write(place / "projects" / "docs" / "a.txt", "who", 315_532_800.0)  # 1980, as robocopy marks
    _back_up(src, place)
    assert _kept(place) == []
    assert (place / "projects" / "docs" / "a.txt.unfinished").is_file()


def test_no_room_moves_and_copies_nothing(
    copier: Copier, folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = folders
    _write(src / "a.txt", "first")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    monkeypatch.setattr(earlier.shutil, "disk_usage", lambda _: SimpleNamespace(free=3))
    result = _back_up(src, place)
    assert result["status"] == "failed" and "Not enough room" in result["error"]
    assert (place / "projects" / "docs" / "a.txt").read_text(encoding="utf-8") == "first"
    assert not (place / "earlier").exists()


def test_a_name_that_cannot_be_kept_is_left_as_it_is_and_named(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    _write(src / "report", "a file now")
    _write(place / "projects" / "docs" / "report" / "inside.txt", "a folder before")
    result = _back_up(src, place)
    assert result["status"] == "partial" and result["not_copied"] == ["report"]
    assert (place / "projects" / "docs" / "report" / "inside.txt").is_file()


def test_rsync_is_told_to_leave_the_name_out(tmp_path: Path) -> None:
    plan = earlier.Plan(left_files=["a[1].txt"], left_folders=["b"])
    assert earlier.leave_out_args("rsync", tmp_path, plan) == [
        "--exclude",
        "/a\\[1].txt",
        "--exclude",
        "/b",
    ]


def test_rsync_keeps_other_content_of_the_same_size_and_time(
    folders: tuple[Path, Path],
) -> None:
    src, place = folders
    _write(src / "a.txt", "aaaa")
    _write(place / "projects" / "docs" / "a.txt", "bbbb")
    kwargs: dict[str, Any] = {"excluded": [], "skipped": []}
    copy = place / "projects" / "docs"
    assert earlier.look(src, copy, method="rsync", **kwargs).changed == ["a.txt"]
    assert earlier.look(src, copy, method="robocopy", **kwargs).changed == []


def test_earlier_versions_are_counted_apart_and_known_as_plain_copies(
    copier: Copier, folders: tuple[Path, Path]
) -> None:
    src, place = folders
    own = place / "install"
    _write(src / "a.txt", "first")
    _back_up(src, own)
    _write(src / "a.txt", "second one", OLD + 100)
    _back_up(src, own)
    install = SimpleNamespace(folder="install", top_repository="")

    sizes = backup_runner.measure_backup_size(str(place), "robocopy", None, install)  # type: ignore[arg-type]

    assert sizes["files"]["bytes"] == len("second one")
    assert sizes["files"]["earlier_bytes"] == len("first")
    held = str(own / "earlier")
    assert backup_runner.plain_copies_at(str(place), [held], []) == [held]


@pytest.mark.skipif(os.name != "nt", reason="the real robocopy is on Windows only")
def test_real_robocopy_keeps_a_changed_file_and_puts_back_a_locked_one(
    folders: tuple[Path, Path],
) -> None:
    import ctypes

    src, place = folders
    _write(src / "a.txt", "first")
    _write(src / "locked.txt", "before")
    _back_up(src, place)
    _write(src / "a.txt", "second one", OLD + 100)
    _write(src / "locked.txt", "after the change", OLD + 100)
    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ, shared with nobody, OPEN_EXISTING
    handle = kernel.CreateFileW(str(src / "locked.txt"), 0x80000000, 0, None, 3, 0, None)
    try:
        result = _back_up(src, place)
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))
    copy = place / "projects" / "docs"
    assert result["status"] == "failed"
    assert (copy / "a.txt").read_text(encoding="utf-8") == "second one"
    assert (copy / "locked.txt").read_text(encoding="utf-8") == "before"
    assert _kept(place) == ["first"]
