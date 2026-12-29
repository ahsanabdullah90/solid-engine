"""Updating an installed app from a package file: what is refused before anything is stopped."""

from __future__ import annotations

import os
import shutil
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import paths, update_run, updater


def package(folder: Path, version: str, *, name: str = "SolidEngine") -> Path:
    path = folder / f"{name}-{version}-full.nupkg"
    with zipfile.ZipFile(path, "w") as packed:
        described = f"<package><metadata><id>{name}</id><version>{version}</version>"
        packed.writestr(f"{name}.nuspec", described + "</metadata></package>")
        packed.writestr("lib/app/file.txt", "program")
    return path


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    install = tmp_path / "SolidEngine"
    program = install / "current"
    program.mkdir(parents=True)
    (program / "installed.json").write_text(
        '{"installed": true, "version": "2.0.1+abc"}', encoding="utf-8"
    )
    (install / "packages").mkdir()
    monkeypatch.setattr(paths, "PROGRAM_DIR", program)
    monkeypatch.setattr(paths, "PROGRAM_ROOT", install)
    monkeypatch.setattr(paths, "BUNDLED_DIR", program / "bundled")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path / "data")
    return install


def test_a_newer_package_with_the_right_fingerprint_is_kept_beside_the_old_one(
    installed: Path, tmp_path: Path
) -> None:
    old = package(installed / "packages", "2.0.1")
    new = package(tmp_path, "2.0.2")

    assert update_run.begin(new, update_run.sha256_of(new).upper()) == ("2.0.1", "2.0.2")

    assert update_run.kept("2.0.1").read_bytes() == old.read_bytes()
    assert update_run.kept("2.0.2").read_bytes() == new.read_bytes()


@pytest.mark.parametrize("version", ["2.0.1", "2.0.0", "1.9.9", "2.0.1+zzz"])
def test_the_same_or_an_older_version_is_refused(
    installed: Path, tmp_path: Path, version: str
) -> None:
    package(installed / "packages", "2.0.1")
    new = package(tmp_path, version)

    with pytest.raises(update_run.Refused, match=r"this is version 2\.0\.1"):
        update_run.begin(new, update_run.sha256_of(new))

    assert not update_run.updates_dir().exists()


def test_a_wrong_fingerprint_a_foreign_package_and_junk_are_refused(
    installed: Path, tmp_path: Path
) -> None:
    package(installed / "packages", "2.0.1")
    new = package(tmp_path, "2.0.2")
    other = package(tmp_path, "3.0.0", name="SomethingElse")
    junk = tmp_path / "junk.nupkg"
    junk.write_bytes(b"not a zip")

    with pytest.raises(update_run.Refused, match="fingerprint"):
        update_run.begin(new, "0" * 64)
    with pytest.raises(update_run.Refused, match="not a Solid Engine package"):
        update_run.begin(other, update_run.sha256_of(other))
    with pytest.raises(update_run.Refused, match="not an update package"):
        update_run.begin(junk, update_run.sha256_of(junk))
    with pytest.raises(update_run.Refused, match="no file"):
        update_run.begin(tmp_path / "missing.nupkg", "0" * 64)
    assert not update_run.updates_dir().exists()


def test_without_the_old_package_there_is_no_way_back_so_no_update(
    installed: Path, tmp_path: Path
) -> None:
    new = package(tmp_path, "2.0.2")

    with pytest.raises(update_run.Refused, match="no way back"):
        update_run.begin(new, update_run.sha256_of(new))


def test_a_clone_is_not_updated_this_way(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths, "BUNDLED_DIR", None)

    with pytest.raises(update_run.Refused, match="installed app"):
        update_run.begin(tmp_path / "x.nupkg", "0" * 64)


def test_a_kept_package_that_changed_is_never_handed_over(installed: Path, tmp_path: Path) -> None:
    update_run.keep(package(tmp_path, "2.0.2"), "2.0.2")
    (update_run.updates_dir() / "2.0.2.nupkg").write_bytes(b"something else")

    with pytest.raises(updater.UpdaterError, match="damaged"):
        update_run.kept("2.0.2")


def test_the_old_package_goes_a_week_after_the_new_version_was_accepted(
    installed: Path, tmp_path: Path
) -> None:
    update_run.keep(package(tmp_path, "2.0.1"), "2.0.1")
    update_run.keep(package(tmp_path, "2.0.2"), "2.0.2")
    journal = update_run.journal_file()
    journal.write_text(
        '{"old": "2.0.1", "new": "2.0.2", "state": "accepted", "settled": true}', encoding="utf-8"
    )

    update_run.tidy(journal)
    assert (update_run.updates_dir() / "2.0.1.nupkg").exists()

    week_ago = time.time() - update_run.KEEP_OLD_PACKAGE - 60
    os.utime(journal, (week_ago, week_ago))
    update_run.tidy(journal)

    assert not (update_run.updates_dir() / "2.0.1.nupkg").exists()
    assert (update_run.updates_dir() / "2.0.2.nupkg").exists()


def test_without_an_update_a_start_does_nothing(installed: Path) -> None:
    def never() -> None:
        raise AssertionError("nothing is run")

    steps = update_run.parts(lambda *_: never(), never)

    assert update_run.at_start(steps) == updater.START


def test_the_check_of_a_version_starts_the_database_first(tmp_path: Path) -> None:
    """After going back without a database change nothing else has started it."""
    ran: list[str] = []

    def script(name: str, *args: str) -> str | None:
        ran.append(args[0] if args else name)
        return '{"api_port": 8123}' if args[:1] == ("prepare",) else None

    update_run.parts(script, lambda port: ran.append(f"api {port}")).check_start()

    assert ran == ["prepare", "start", "ready", "api 8123"]


def test_a_second_update_goes_back_to_the_copy_kept_from_the_first(
    installed: Path, tmp_path: Path
) -> None:
    """``Update.exe`` leaves no package behind, and older copies of ours are not collected."""
    update_run.keep(package(tmp_path, "2.0.0"), "2.0.0")
    update_run.keep(package(tmp_path, "2.0.1"), "2.0.1")
    new = package(tmp_path, "2.0.2")

    assert update_run.begin(new, update_run.sha256_of(new)) == ("2.0.1", "2.0.2")

    left = sorted(p.name for p in update_run.updates_dir().glob("*.nupkg"))
    assert left == ["2.0.1.nupkg", "2.0.2.nupkg"]


def test_a_file_that_changes_between_the_check_and_the_copy_is_not_used(
    installed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package(installed / "packages", "2.0.1")
    new = package(tmp_path, "2.0.2")
    real = shutil.copyfile

    def swapped(source: Path, target: Path) -> None:
        real(source, target)
        if Path(source) == new:
            Path(target).write_bytes(b"another file")

    monkeypatch.setattr(update_run.shutil, "copyfile", swapped)

    with pytest.raises(update_run.Refused, match="changed while"):
        update_run.begin(new, update_run.sha256_of(new))

    assert not list(update_run.updates_dir().glob("2.0.2*"))


def test_a_full_drive_is_refused_in_plain_words(
    installed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package(installed / "packages", "2.0.1")
    new = package(tmp_path, "2.0.2")
    monkeypatch.setattr(update_run.shutil, "disk_usage", lambda _: SimpleNamespace(free=1024))

    with pytest.raises(update_run.Refused, match="not enough room"):
        update_run.begin(new, update_run.sha256_of(new))

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.undo()
    monkeypatch.setattr(update_run.shutil, "copyfile", full)
    with pytest.raises(update_run.Refused, match="could not be kept"):
        update_run.keep(new, "2.0.2")
    assert not list(update_run.updates_dir().glob("*.tmp"))


def test_going_back_is_told_once(installed: Path, tmp_path: Path) -> None:
    journal = update_run.journal_file()
    journal.parent.mkdir(parents=True)
    journal.write_text(
        '{"old": "2.0.1", "new": "2.0.2", "state": "gone_back", "settled": true, '
        '"failure": "checking: it did not start", "old_check_failure": "nor did the old"}',
        encoding="utf-8",
    )

    told = update_run.gone_back_news()

    assert told is not None
    assert "update to 2.0.2 did not work" in told
    assert "still version 2.0.1" in told
    assert "it did not start" in told and "nor did the old" in told
    assert update_run.gone_back_news() is None
    assert updater.read_journal(journal).state == updater.GONE_BACK
