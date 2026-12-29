"""Only a current reading of the whole file, with nothing private, lets anything be sent."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.db.models import Asset
from app.services import read_result
from app.services.read_result import (
    keep_read_result,
    may_send_text,
    may_send_whole,
    read_and_keep,
)
from app.services.readers.items import Part, Reason, Skipped
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult


def _read(*, private: bool = False, skipped: tuple[Skipped, ...] = (), text: bool = True):
    asset = Asset(sha256="a" * 64)
    result = ReadResult("words", private, skipped, not skipped, text)
    keep_read_result(asset, result, "a" * 64)
    return asset


def test_a_file_never_read_sends_nothing() -> None:
    asset = Asset(sha256="a" * 64)
    assert not may_send_whole(asset) and not may_send_text(asset)


def test_a_clean_complete_reading_may_be_sent() -> None:
    asset = _read()
    assert may_send_whole(asset) and may_send_text(asset)


def test_private_content_sends_nothing() -> None:
    asset = _read(private=True)
    assert not may_send_whole(asset) and not may_send_text(asset)


def test_a_skipped_picture_stops_the_whole_file_only() -> None:
    asset = _read(skipped=(Skipped(Part.PICTURE, Reason.PICTURE, 1),))
    assert not may_send_whole(asset) and may_send_text(asset)
    assert asset.read_skipped == [{"part": "picture", "number": 1, "reason": "picture"}]


def test_missing_text_sends_nothing() -> None:
    asset = _read(skipped=(Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),), text=False)
    assert not may_send_whole(asset) and not may_send_text(asset)


@pytest.mark.parametrize(
    "change",
    [{"sha256": "b" * 64}, {"sha256": None}, {"reader_version": "0"}],
    ids=["changed file", "no fingerprint", "older reader"],
)
def test_an_old_reading_does_not_count(change: dict) -> None:
    asset = _read()
    for name, value in change.items():
        setattr(asset, name, value)
    assert not may_send_whole(asset) and not may_send_text(asset)


async def test_a_file_is_read_in_the_child_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "card.txt"
    file.write_text("CNIC 35201-1234567-1")
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    child = ReaderProcess()
    monkeypatch.setattr(read_result, "reader_process", child)
    asset = Asset(full_path=str(file), sha256=sha)
    try:
        assert await read_and_keep(asset)
    finally:
        child.close()
    assert asset.private_found is True and asset.read_complete is True
    assert asset.read_sha256 == sha and not may_send_whole(asset)


async def test_a_file_only_online_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    monkeypatch.setattr(read_result, "is_online_only", lambda stat: True)
    monkeypatch.setattr(read_result.reader_process, "read", lambda path: pytest.fail("opened"))
    asset = Asset(full_path=str(file), sha256="a" * 64)
    assert not await read_and_keep(asset) and asset.reader_version is None
