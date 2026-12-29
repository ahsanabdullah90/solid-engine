"""Only a current reading of the whole file, with nothing private, lets anything be sent."""

from __future__ import annotations

import pytest

from app.db.models import Asset
from app.services.read_result import keep_read_result, may_send_text, may_send_whole
from app.services.readers.items import Part, Reason, Skipped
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
