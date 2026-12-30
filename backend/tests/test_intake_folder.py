"""The intake folder: a file is read only once it has finished arriving."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import intake


def test_a_file_waits_until_it_stays_the_same(tmp_path: Path) -> None:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"first half")

    assert not intake.settled(scan, now=100.0)
    assert not intake.settled(scan, now=129.0)
    scan.write_bytes(b"first half, second half")
    assert not intake.settled(scan, now=131.0)  # it grew: the wait starts again
    assert not intake.settled(scan, now=160.0)
    assert intake.settled(scan, now=161.0)


def test_a_file_still_held_by_its_writer_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"x")
    assert not intake.settled(scan, now=100.0)

    def locked(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("in use by another program")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "open", locked)
        assert not intake.settled(scan, now=200.0)
    assert not intake.settled(scan, now=201.0)  # released: watched again from here
    assert intake.settled(scan, now=231.0)


def test_a_file_that_is_gone_is_not_settled(tmp_path: Path) -> None:
    assert not intake.settled(tmp_path / "nothing.pdf", now=1.0)


def test_folders_inside_one_another_are_told(tmp_path: Path) -> None:
    other = str(tmp_path / "Documents")
    assert intake.overlaps(tmp_path / "Documents" / "Intake", [other]) == other
    assert intake.overlaps(tmp_path, [other]) == other
    assert intake.overlaps(tmp_path / "Intake", [other]) is None
