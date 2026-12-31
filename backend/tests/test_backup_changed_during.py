"""A file written to while the backup runs is not a damaged copy, and it is never skipped silently."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.db.models import AuditLog
from app.modules.backups import runner, verified
from app.services.backup_folder import Install

OLD = datetime(2001, 1, 1, tzinfo=UTC).timestamp()


@pytest.fixture(autouse=True)
def _place_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use a stand-in database. The mark of a place: test_backup_place_mark.py."""

    async def no_problem(*a: object) -> None:
        return None

    monkeypatch.setattr(runner, "place_problem", no_problem)


def _copied(tmp_path: Path) -> tuple[Path, Path, dict[str, tuple[int, int]]]:
    """A folder, its picture, and a faithful copy of it."""
    src, dest = tmp_path / "src", tmp_path / "dest"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("alpha")
    (src / "sub" / "b.txt").write_text("bravo")
    before = runner.take_picture(src)
    shutil.copytree(src, dest)
    return src, dest, before


def test_a_new_file_is_counted_and_is_no_mismatch(tmp_path: Path) -> None:
    src, dest, before = _copied(tmp_path)
    (src / "new.txt").write_text("written during the copy")

    check = runner.verify_copy(src, dest, before=before)

    assert check["ok"] is True and check["checked"] == 2
    assert check["changed_during"] == 1 and check["changed_during_files"] == ["new.txt"]


def test_a_file_renamed_in_with_an_old_date_counts_as_new(tmp_path: Path) -> None:
    src, dest, before = _copied(tmp_path)
    brought = tmp_path / "old.txt"
    brought.write_text("from long ago")
    os.utime(brought, (OLD, OLD))
    brought.rename(src / "old.txt")

    check = runner.verify_copy(src, dest, before=before)

    assert check["ok"] is True and check["changed_during_files"] == ["old.txt"]


def test_a_file_rewritten_during_the_copy_is_not_compared(tmp_path: Path) -> None:
    src, dest, before = _copied(tmp_path)
    (src / "a.txt").write_text("alpha, and more since")

    check = runner.verify_copy(src, dest, before=before)

    assert check["ok"] is True and check["checked"] == 1
    assert check["changed_during_files"] == ["a.txt"]


def test_a_file_changed_between_the_look_and_the_hash_is_no_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dest, before = _copied(tmp_path)
    real = runner.compute_sha256

    def written_to_meanwhile(path: Path) -> str | None:
        if path == src / "a.txt":
            path.write_text("ALPHA")  # the same size, a new time
            os.utime(path, (OLD, OLD))
        return real(path)

    monkeypatch.setattr(runner, "compute_sha256", written_to_meanwhile)

    check = runner.verify_copy(src, dest, before=before)

    assert check["ok"] is True and check["checked"] == 1
    assert check["changed_during_files"] == ["a.txt"]


def test_a_damaged_copy_of_an_unchanged_file_is_still_a_mismatch(tmp_path: Path) -> None:
    src, dest, before = _copied(tmp_path)
    kept = (dest / "a.txt").stat()
    (dest / "a.txt").write_text("ALPHA")  # the same size and time, other content
    os.utime(dest / "a.txt", ns=(kept.st_atime_ns, kept.st_mtime_ns))
    (dest / "sub" / "b.txt").unlink()

    check = runner.verify_copy(src, dest, before=before)

    assert check["ok"] is False and check["changed_during"] == 0
    assert {m["problem"] for m in check["mismatches"]} == {"content differs", "missing"}


@pytest.mark.parametrize(
    "check,compared",
    [
        ({"ok": True, "checked": 3, "changed_during": 1}, True),
        ({"ok": True, "checked": 0, "changed_during": 2}, False),
        ({"ok": True, "checked": 0, "changed_during": 0}, True),  # an empty folder, as before
        ({"ok": True, "checked": 3}, True),  # recorded before this was counted
    ],
)
def test_a_folder_with_nothing_compared_does_not_count(
    check: dict[str, Any], compared: bool
) -> None:
    row = AuditLog(
        action_type="BACKUP_SNAPSHOT",
        details={"method": {"method": "rsync"}, "projects": {"f": {"verification": check}}},
    )
    assert verified._copy_was_compared(row) is compared


async def test_the_run_stays_ok_and_says_how_many_files_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_backup_folders(
        db: Any, report: dict[str, Any], target: str, method: str, **_kw: Any
    ) -> None:
        check = {"ok": True, "checked": 1, "mismatches": [], "changed_during": 2}
        report["projects"]["Atlas"] = {"status": "ok", "verification": check}

    incidents: list[dict[str, Any]] = []

    async def fake_incident(**kw: Any) -> None:
        incidents.append(kw)

    class DB:
        def add(self, row: Any) -> None:
            pass

        async def commit(self) -> None:
            pass

    async def get_install(db: Any) -> Install:
        return Install(folder="pc")

    monkeypatch.setattr(runner, "get_install", get_install)
    monkeypatch.setattr(runner, "_backup_folders", fake_backup_folders)
    monkeypatch.setattr(runner, "record_incident", fake_incident)
    monkeypatch.setattr(runner, "backup_profile", lambda t: {"robocopy": True, "windows": True})

    report = await runner._run_cycle(DB(), "D:\\B", False, True, 14)  # type: ignore[arg-type]

    assert report["status"] == "ok" and incidents == []
    assert report["reason"] == ("2 files changed while the backup ran. The next backup takes them.")
