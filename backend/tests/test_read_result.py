"""Only a current reading of the whole file, with nothing private, lets anything be sent."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from read_state import READ_CLEAN

from app.db.models import Asset, AssetStatus
from app.modules.chat.rag import context_is_private
from app.modules.cloud_storage import cloud_reconciliation
from app.modules.duplicates.compare import check_cloud_diff_privacy
from app.modules.expiry_dates.tracker import is_private_file
from app.services import rclone, read_result
from app.services.read_result import (
    READ_AGAIN,
    keep_read_result,
    read_again,
    read_and_keep,
    why_file_stays,
    why_text_stays,
)
from app.services.readers.items import Part, Reason, Skipped
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult


def _read(*, private: bool = False, skipped: tuple[Skipped, ...] = (), text: bool = True):
    asset = Asset(sha256="a" * 64, full_path="a.txt")
    result = ReadResult("words", private, skipped, not skipped, text)
    keep_read_result(asset, result, "a" * 64)
    return asset


def test_a_file_never_read_sends_nothing() -> None:
    asset = Asset(sha256="a" * 64, full_path="a.txt")
    assert why_file_stays(asset, asset.sha256) is not None and why_text_stays(asset) is not None


def test_a_clean_complete_reading_may_be_sent() -> None:
    asset = _read()
    assert (why_file_stays(asset, asset.sha256) is None) and (why_text_stays(asset) is None)


def test_private_content_sends_nothing() -> None:
    asset = _read(private=True)
    assert why_file_stays(asset, asset.sha256) is not None and why_text_stays(asset) is not None


def test_a_skipped_picture_stops_the_whole_file_only() -> None:
    asset = _read(skipped=(Skipped(Part.PICTURE, Reason.PICTURE, 1),))
    assert why_file_stays(asset, asset.sha256) is not None and (why_text_stays(asset) is None)
    assert asset.read_skipped == [{"part": "picture", "number": 1, "reason": "picture"}]


def test_missing_text_sends_nothing() -> None:
    asset = _read(skipped=(Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),), text=False)
    assert why_file_stays(asset, asset.sha256) is not None and why_text_stays(asset) is not None


@pytest.mark.parametrize(
    "change",
    [{"sha256": "b" * 64}, {"sha256": None}, {"reader_version": "0"}],
    ids=["changed file", "no fingerprint", "older reader"],
)
def test_an_old_reading_does_not_count(change: dict) -> None:
    asset = _read()
    for name, value in change.items():
        setattr(asset, name, value)
    assert why_file_stays(asset, asset.sha256) is not None and why_text_stays(asset) is not None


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
    assert asset.read_sha256 == sha and why_file_stays(asset, asset.sha256) is not None


async def test_a_file_only_online_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    monkeypatch.setattr(read_result, "is_online_only", lambda stat: True)
    monkeypatch.setattr(read_result.reader_process, "read", lambda path: pytest.fail("opened"))
    asset = Asset(full_path=str(file), sha256="a" * 64)
    assert not await read_and_keep(asset) and asset.reader_version is None


def test_a_picture_is_left_to_the_rules_for_text_read_from_it() -> None:
    assert why_text_stays(Asset(sha256="a" * 64, full_path="photo.jpg")) is None


def test_every_way_to_the_cloud_refuses_a_file_not_read() -> None:
    asset = SimpleNamespace(
        full_path="/data/plan.txt",
        filename="plan.txt",
        ext=".txt",
        root_id=uuid.uuid4(),
        id=uuid.uuid4(),
        sha256="a" * 64,
        reader_version=None,
        read_sha256=None,
        extracted_text_preview="Timber and nails.",
    )
    facts = {"scope_sensitive": False, "local_only_roots": set(), "sensitive_asset_ids": set()}
    assert context_is_private([("Timber.", asset)], **facts)
    assert check_cloud_diff_privacy([(asset, None)]) == [f"plan.txt ({READ_AGAIN})"]
    assert is_private_file(asset, False, "Timber and nails.", "other")


async def test_the_background_reading_never_fetches_an_online_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    monkeypatch.setattr(read_result, "is_online_only", lambda stat: True)
    monkeypatch.setattr(read_result.settings, "read_online_only_files", True)
    monkeypatch.setattr(read_result.reader_process, "read", lambda path: pytest.fail("opened"))
    asset = Asset(full_path=str(file), sha256="a" * 64)
    assert not await read_again(None, asset, download=False)  # type: ignore[arg-type]


def test_every_reason_has_plain_words() -> None:
    assert set(read_result.LEFT_OUT) == set(Reason)
    why = why_text_stays(_read(skipped=(Skipped(Part.BODY, Reason.NEEDS_OCR),), text=False))
    assert why is not None and "scanned pages" in why and "needs_ocr" not in why


def test_the_upload_copy_of_a_read_only_file_is_removed(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    file.chmod(0o444)
    with cloud_reconciliation._private_copy(file) as copy:
        assert copy.read_text() == "words" and os.access(copy, os.W_OK)
        assert copy.stat().st_mode & 0o200
        assert copy.stat().st_mtime_ns == file.stat().st_mtime_ns
    assert not cloud_reconciliation.UPLOAD_DIR.exists()


@pytest.mark.parametrize("trouble", ["full disk", "locked file"])
def test_a_copy_that_cannot_be_made_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    if trouble == "full disk":
        monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    else:

        def locked(*args: object) -> None:
            raise PermissionError

        monkeypatch.setattr(shutil, "copyfile", locked)
    monkeypatch.setattr(rclone, "copy_file", lambda *args: pytest.fail("sent"))
    monkeypatch.setattr(cloud_reconciliation, "is_rclone_available", lambda: True)
    with pytest.raises(cloud_reconciliation.UploadCopyError, match="nothing was sent"):
        cloud_reconciliation.upload_and_verify_via_rclone(file, "r:", "a.txt")
    assert not cloud_reconciliation.UPLOAD_DIR.exists()


@pytest.mark.parametrize("name", ["note.txt", "photo.jpg"])
@pytest.mark.parametrize(
    "status", [AssetStatus.ARCHIVED, AssetStatus.QUARANTINED, AssetStatus.MISSING]
)
def test_a_file_that_is_gone_sends_nothing(name: str, status: AssetStatus) -> None:
    asset = SimpleNamespace(**READ_CLEAN, full_path=f"/x/{name}", status=status)
    assert why_text_stays(asset) and why_file_stays(asset, READ_CLEAN["sha256"])
    asset.status = AssetStatus.INDEXED
    assert why_text_stays(asset) is None
