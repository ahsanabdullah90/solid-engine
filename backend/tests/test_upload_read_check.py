# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""An upload sends the whole file, so only a file that was read in full goes without asking."""

from __future__ import annotations

import uuid
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from sqlalchemy import func, select
from test_cloud_outbound import (  # noqa: F401
    _file,
    _record,
    client,
    database,
    needs_db,
)

from app.api import routes_cloud
from app.db.models import Asset, AssetChunk
from app.db.models_cloud import CloudSyncState
from app.db.session import AsyncSessionLocal
from app.services.extractors import MAX_STORED_CHUNKS, extract_content_cpu
from app.workers.arq_worker import store_text
from app.workers.gpu_service import TRANSCRIPT_CUT


def reason(path: Path, source: str | None, *, text: str = "Some words.", pieces: int = 1) -> Any:
    asset = Asset(
        full_path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        size_bytes=path.stat().st_size,
        text_source=source,
    )
    return routes_cloud._not_read_in_full(asset, pieces, text)


def plain(folder: Path, name: str, content: str = "Some words.") -> Path:
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path


def pdf(path: Path, *pages: str, form: str | None = None) -> Path:
    """A small PDF with one line of typed text per page ("" = an empty page)."""
    count = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
    field = 4 + 2 * count
    acroform = f" /AcroForm << /Fields [{field} 0 R] >>" if form else ""
    objects = [
        f"<< /Type /Catalog /Pages 2 0 R{acroform} >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, line in enumerate(pages):
        stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET" if line else ""
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    if form:
        objects.append(f"<< /FT /Tx /T (holder) /V ({form}) >>")
    body, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n".encode()
    table = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    table += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    table += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    path.write_bytes(body + table.encode())
    return path


def scan(path: Path, pages: int) -> Path:
    """A PDF of photographed pages: one picture each, no typed text."""
    images = [Image.new("RGB", (60, 80), "white") for _ in range(pages)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path


def docx(path: Path, *, header: str = "", picture: bool = False) -> Path:
    import docx as python_docx

    document = python_docx.Document()
    document.add_paragraph("Meeting notes about the garden.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Roses", "Twelve"
    if header:
        document.sections[0].header.paragraphs[0].text = header
    if picture:
        image = path.with_suffix(".png")
        Image.new("RGB", (10, 10)).save(image)
        document.add_picture(str(image))
    document.save(str(path))
    return path


# ------------------------------------------------------------------ what counts as read
@pytest.mark.parametrize("name", ["sheet.xlsx", "slides.pptx", "bundle.zip", "setup.exe", ".env"])
def test_a_kind_the_app_cannot_read_is_never_counted_as_read(tmp_path: Path, name: str) -> None:
    assert reason(plain(tmp_path, name), "file") == "the app cannot read this kind of file"


def test_a_short_text_file_read_from_the_file_is_read(tmp_path: Path) -> None:
    assert reason(plain(tmp_path, "prices.txt"), "file") is None


@pytest.mark.parametrize(
    ("content", "source", "text", "pieces", "why"),
    [
        ("x" * 40_000, "file", "x", 1, "longer than the part that is read"),
        ("x", "file", "x", MAX_STORED_CHUNKS, "longer than the part that is kept"),
        ("x", None, "x", 1, "not recorded"),
        ("x", "cloud_only", "x", 1, "not recorded"),
        ("x", "file", "", 0, "no text was read"),
        ("x", "file", "P\x00a\x00s\x00", 1, "could not be decoded"),
        ("x", "file", "caf\ufffd", 1, "could not be decoded"),
    ],
)
def test_a_text_file_that_may_hold_more_than_was_checked(
    tmp_path: Path, content: str, source: str | None, text: str, pieces: int, why: str
) -> None:
    path = plain(tmp_path, "notes.txt", content)
    assert why in reason(path, source, text=text, pieces=pieces)


def test_sound_needs_a_full_transcript_and_video_is_never_read(tmp_path: Path) -> None:
    sound = plain(tmp_path, "memo.mp3")
    assert reason(sound, "whisper") is None
    assert "not finished" in reason(sound, "waiting_transcript")
    cut = f"Hello.\n{TRANSCRIPT_CUT}10 minutes.]"
    assert reason(sound, "whisper", text=cut) == "only its start was transcribed"
    assert "video" in reason(plain(tmp_path, "clip.mp4"), "whisper")


def test_typed_pdf_pages_are_read_unless_something_on_them_is_skipped(tmp_path: Path) -> None:
    from pypdf import PdfWriter
    from pypdf.annotations import FreeText

    good = pdf(tmp_path / "good.pdf", "Invoice for paint", "Second page")
    assert reason(good, "file") is None

    assert "without typed text" in reason(pdf(tmp_path / "gap.pdf", "One", ""), "file")
    assert "form" in reason(pdf(tmp_path / "form.pdf", "Fill in", form="secret"), "file")

    writer = PdfWriter(clone_from=str(good))
    writer.add_annotation(0, FreeText(text="private remark", rect=(10, 10, 200, 40)))
    writer.write(str(tmp_path / "noted.pdf"))
    assert "comments" in reason(tmp_path / "noted.pdf", "file")

    writer = PdfWriter(clone_from=str(good))
    writer.add_attachment("inside.txt", b"private")
    writer.write(str(tmp_path / "attached.pdf"))
    assert "attached" in reason(tmp_path / "attached.pdf", "file")

    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    assert reason(tmp_path / "broken.pdf", "file") == "it could not be checked"


def test_scanned_pages_are_read_only_up_to_the_readers_limit(tmp_path: Path) -> None:
    short = scan(tmp_path / "short.pdf", 2)
    long = scan(tmp_path / "long.pdf", 21)

    assert reason(short, "tesseract") is None
    assert reason(long, "windows_ocr") == "only its first 20 pages were read"
    assert reason(long, "docling") is None  # reads every page
    assert "not finished" in reason(short, "waiting_ocr")
    assert "not finished" in reason(short, "ocr_failed")
    assert "pictures" in reason(short, "file")


def test_a_picture_is_read_only_when_it_holds_one(tmp_path: Path) -> None:
    one, two = tmp_path / "one.png", tmp_path / "two.tiff"
    Image.new("RGB", (10, 10)).save(one)
    Image.new("RGB", (10, 10)).save(two, save_all=True, append_images=[Image.new("RGB", (10, 10))])

    assert reason(one, "tesseract") is None
    assert reason(two, "tesseract") == "only the first picture in it was read"


def test_a_word_file_is_read_only_when_it_holds_nothing_else(tmp_path: Path) -> None:
    text = "Meeting notes about the garden.\nRoses | Twelve"
    assert reason(docx(tmp_path / "good.docx"), "file", text=text) is None

    headed = docx(tmp_path / "head.docx", header="Account 0123456789")
    assert "headers" in reason(headed, "file", text=text)
    pictured = docx(tmp_path / "picture.docx", picture=True)
    assert "pictures" in reason(pictured, "file", text=text)

    other = docx(tmp_path / "extra.docx")
    with zipfile.ZipFile(other, "a") as archive:
        archive.writestr("word/afchunk.mht", "private")
    assert "files inside" in reason(other, "file", text=text)


# ------------------------------------------------------------------ the upload itself
async def _read(asset_id: uuid.UUID) -> int:
    """Read the file as the worker does; returns how many pieces were kept."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        extraction = extract_content_cpu(asset.full_path, asset_id=str(asset.id))
        asset.text_source = "file"
        await store_text(db, asset, extraction.text, extraction.chunks)
        await db.commit()
        return await db.scalar(
            select(func.count()).select_from(AssetChunk).where(AssetChunk.asset_id == asset_id)
        )


@needs_db
async def test_upload_sends_only_what_was_read_in_full(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def fake_upload(local_path: Path, **wanted: Any) -> dict[str, Any]:
        sent.append(local_path.name)
        return {
            "remote_md5": "a" * 32,
            "remote_sha256": "b" * 64,
            "remote_size_bytes": 1,
            "verified": True,
            "remote_path": wanted["remote_rel_path"],
            "local_md5": "a" * 32,
            "local_sha256": wanted["expected_sha256"],
        }

    monkeypatch.setattr(routes_cloud, "upload_and_verify_via_rclone", fake_upload)
    monkeypatch.setattr(routes_cloud, "cloud_files_named", lambda *_: [])
    folder = tmp_path / "docs"

    async def upload(asset: Asset) -> httpx.Response:
        record = await _record(asset, CloudSyncState.NEEDS_UPLOAD)
        return await client.post(f"/api/cloud/upload/{record}")

    for name in ("sheet.xlsx", "slides.pptx", "bundle.zip"):
        refused = await upload(await _file(folder, name, "Numbers for the garden shed."))
        assert refused.status_code == 403, name
        assert "cannot read this kind of file" in refused.json()["detail"]

    words = "The garden needs water in the evening.\n" * 2000
    long = await _file(folder, "long.txt", words + "Passport number X1234567.")
    await _read(long.id)
    refused = await upload(long)
    assert refused.status_code == 403 and "longer than" in refused.json()["detail"]

    headings = "".join(f"# Part {i}\nShort.\n" for i in range(40))
    many = await _file(folder, "many.md", headings)
    assert await _read(many.id) == MAX_STORED_CHUNKS
    refused = await upload(many)
    assert refused.status_code == 403 and "longer than" in refused.json()["detail"]
    assert sent == []

    short = await _file(folder, "prices.txt", "Paint and brushes for the shed. " * 20)
    await _read(short.id)
    assert (await upload(short)).status_code == 200
    assert sent == ["prices.txt"]
