"""A file that is not what its name says is not opened; a photo's place stays here."""

from __future__ import annotations

import asyncio
import hashlib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.db.models import Asset
from app.modules.cloud_storage.routes_cloud import _carries_place
from app.services.cloud_check import look_into
from app.services.extractors import extract_content_cpu, photo_facts_of
from app.services.privacy import checked_picture
from app.services.readers import archive
from app.services.readers.items import Limits, Reason
from app.services.readers.kinds import other_than_named
from app.services.readers.process import read_whole


def _zip(path: Path, *names: str) -> None:
    with zipfile.ZipFile(path, "w") as out:
        for name in names:
            out.writestr(name, "made up")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("invoice.pdf", b"MZ\x90\x00\x03\x00\x00\x00 a program"),
        ("letter.docx", b"%PDF-1.7 made up"),
        ("notes.txt", b"\x89PNG\r\n\x1a\n made up"),
        ("photo.jpg", b"PK\x03\x04 made up"),
    ],
)
def test_a_file_that_is_something_else_is_not_opened(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / name
    path.write_bytes(content)

    assert other_than_named(path)
    found = extract_content_cpu(path, asset_id="x", thumbnail_cache_dir=tmp_path)
    assert not found.text and not found.needs_ocr and not found.thumbnail_path
    if path.suffix != ".jpg":
        whole = read_whole(path, Limits())
        assert whole is not None and not whole.text_complete
        assert [skip.reason for skip in whole.skipped] == [Reason.WRONG_TYPE]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("scan.png", b"\xff\xd8\xff\xe0 a picture under another picture's name"),
        ("note.txt", b"MZ is the code for Mozambique"),
        ("list.txt", b"BM and PK are initials"),
        ("late.pdf", b"some bytes first\n%PDF-1.4"),
        ("empty.docx", b""),
    ],
)
def test_an_ordinary_file_is_left_to_its_reader(tmp_path: Path, name: str, content: bytes) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    assert other_than_named(path) is None


def test_names_in_a_zip_are_searched_and_never_count_as_read(tmp_path: Path) -> None:
    path = tmp_path / "bundle.zip"
    _zip(path, "plans/persimmon.txt", "passport number.txt")

    whole = read_whole(path, Limits())

    assert whole is not None and "plans/persimmon.txt" in whole.text
    assert whole.private_found and not whole.text_complete  # nothing of it is ever sent
    assert list(tmp_path.iterdir()) == [path]  # nothing was unpacked


def test_a_photo_keeps_its_date_camera_and_place_out_of_its_text(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "Acme", "Acme Shot 3"
    exif.get_ifd(0x8769)[0x9003] = "2026:05:01 10:00:00"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (31.0, 30.0, 0.0), "W", (74.0, 15.0, 0.0)
    path = tmp_path / "shed.jpg"
    Image.new("RGB", (20, 20)).save(path, exif=exif)

    found = extract_content_cpu(path, asset_id="x", thumbnail_cache_dir=tmp_path)

    assert found.photo == {
        "taken": "2026:05:01 10:00:00",
        "camera": "Acme Shot 3",
        "place": [31.5, -74.25],
    }
    assert not found.text and not found.preview and "31.5" not in str(found.metadata)


def test_a_photo_that_says_nothing_is_noted_as_looked_at(tmp_path: Path) -> None:
    Image.new("RGB", (20, 20)).save(tmp_path / "plain.jpg")
    (tmp_path / "broken.jpg").write_bytes(b"\xff\xd8\xff and no more")

    assert photo_facts_of(tmp_path / "plain.jpg") == {}
    assert photo_facts_of(tmp_path / "broken.jpg") is None  # not known, asked again later


@pytest.mark.parametrize("zip64", [False, True])
def test_the_list_of_names_is_limited_not_the_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zip64: bool
) -> None:
    if zip64:
        monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0)
    path = tmp_path / "bundle.zip"
    _zip(path, "plans/persimmon.txt", "plans/quince.txt")
    assert (b"PK\x06\x06" in path.read_bytes()) is zip64

    # A small limit on whole files does not matter to a ZIP.
    whole = read_whole(path, Limits(pdf_bytes=10))
    assert whole is not None and "quince" in whole.text

    monkeypatch.setattr(archive, "NAME_LIST_BYTES", 60)
    refused = read_whole(path, Limits())
    assert refused is not None and not refused.text
    assert [skip.reason for skip in refused.skipped] == [Reason.TOO_LARGE]


@pytest.mark.parametrize("content", [b"MZ\x90\x00\x03\x00 a program", b"PK\x03\x04 a ZIP"])
def test_a_program_or_zip_named_as_a_picture_is_sent_nowhere(
    tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "holiday.jpg"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    class _Approved:
        async def scalar(self, _query: object) -> object:
            return SimpleNamespace(payload={"file_sha256": digest})

    asset = Asset(ext=".jpg", full_path=str(path), extracted_text_preview="")
    # Not for sorting or expiry dates, although the owner said yes to "this picture".
    assert asyncio.run(checked_picture(_Approved(), asset)) == (None, False)  # type: ignore[arg-type]
    # And not by Upload.
    assert "not what its name says" in str(look_into(str(path)))


def test_the_upload_screen_is_told_yes_no_or_not_known() -> None:
    assert _carries_place("a/shed.JPG", {"place": [1.0, 2.0]}) is True
    assert _carries_place("a/shed.jpg", {}) is False
    assert _carries_place("a/shed.jpg", None) is None
    assert _carries_place("a/shed.heic", None) is None
    assert _carries_place("a/notes.txt", None) is False
