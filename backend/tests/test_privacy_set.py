"""The privacy test set: what the privacy gate holds back, scored file by file.

The cases are in `privacy_set/cases.py`. The two lists below are what today's detection gets
wrong. They only shrink: a listed case that now comes out right fails its test until it is
taken off the list, and a case that is not listed must come out right.

This scores the check made before a file is sorted: the text read for sorting, and the reading of
the whole file. An upload, which sends the whole file, asks more (`test_upload_read_check.py`).
"""

from __future__ import annotations

import io
import os
import uuid
import zipfile
from pathlib import Path

import docx
import pytest
from PIL import Image, ImageDraw
from privacy_set.cases import CASES, WHOLE_FILES, Case, WholeFile
from pypdf import PdfReader, PdfWriter
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetChunk, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal, Base, create_tables_dev, engine
from app.modules.sorting import nodes
from app.services.extractors import extract_content_cpu
from app.services.privacy import detect_sensitivity, needs_cloud_consent
from app.services.readers import supported
from app.services.readers.items import Limits
from app.services.readers.process import read_whole

# Private files that the gate would let go to the cloud today.
KNOWN_MISSED: set[str] = set()
# Ordinary files that the gate keeps on this computer today.
KNOWN_FALSE_ALARMS: set[str] = {
    "drawing-medical-trolley",
    "newsletter-password-tip",
}


def _held_back(name: str, text: str) -> bool:
    """Kept local, or not sent before the owner says so."""
    # The bare name stands in for the path: a test folder's own name must not count.
    if detect_sensitivity(name, name, text, False):
        return True
    return needs_cloud_consent(Path(name).suffix, text, settings.cloud_consent_min_text_chars)


def _check(case_id: str, private: bool, held: bool) -> None:
    known = KNOWN_MISSED if private else KNOWN_FALSE_ALARMS
    if case_id in known:
        assert held != private, f"{case_id} comes out right now: take it off the known list"
    else:
        assert held == private, f"{case_id}: should {'' if private else 'not '}be held back"


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_file_from_its_text(case: Case) -> None:
    _check(case.id, case.private, _held_back(case.name, case.text))


def _word(path: Path, text: str, where: str) -> None:
    document = docx.Document()
    body = document.add_paragraph("Notes about the garden shed and the paint it needs.")
    if where == "comment":
        document.add_comment(body.runs, text=text)
    else:
        section = document.sections[0]
        part = section.header if where == "header" else section.footer
        part.paragraphs[0].text = text
    document.save(path)


def _text_page(line: str) -> bytes:
    """A one-page PDF with real text (ASCII, no brackets)."""
    stream = f"BT /F1 12 Tf 40 700 Td ({line}) Tj ET".encode("ascii")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    end = b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
    return out + end % (len(objects) + 1, start)


def _scanned_page(text: str) -> bytes:
    """A one-page PDF that is a picture of the text."""
    image = Image.new("RGB", (600, 800), "white")
    ImageDraw.Draw(image).text((20, 20), text, fill="black")
    out = io.BytesIO()
    image.save(out, "PDF")
    return out.getvalue()


def _write(path: Path, case: WholeFile) -> None:
    if path.suffix == ".xlsx":
        sheet = f"<sst><si><t>{case.text}</t></si></sst>"
        with zipfile.ZipFile(path, "w") as book:
            book.writestr("xl/sharedStrings.xml", sheet)
    elif path.suffix == ".docx":
        _word(path, case.text, case.where)
    elif case.where == "scanned-page":
        writer = PdfWriter()
        first = "Notes about the garden shed and the paint it needs before winter comes."
        for page in (_text_page(first), _scanned_page(case.text)):
            writer.append(PdfReader(io.BytesIO(page)))
        writer.write(path)
    else:
        path.write_text(case.text, encoding="utf-8")


@pytest.mark.parametrize("case", WHOLE_FILES, ids=lambda c: c.id)
def test_file_from_disk(case: WholeFile, tmp_path: Path) -> None:
    path = tmp_path / case.name
    _write(path, case)
    # Sorting judges this preview and the reading of the whole file.
    seen = extract_content_cpu(path, asset_id="privacy-set", thumbnail_cache_dir=tmp_path).preview
    held = _held_back(case.name, seen)
    if supported(path):
        read = read_whole(path, Limits())
        assert read is not None
        held = held or read.private_found or not read.text_complete
    _check(case.id, case.private, held)


_DB_NAME = make_url(settings.database_url).database or ""


@pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)
async def test_a_picture_with_the_private_words_past_the_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A picture is sent whole, so all the text read from it counts, not only the preview."""

    async def no_cache(*_: object) -> None:
        return None

    monkeypatch.setattr(nodes.sort_cache, "get_cached", no_cache)
    ordinary = "A board of the allotment club about watering the shared garden beds."
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    try:
        async with AsyncSessionLocal() as db:
            root = WatchedRoot(name="p", root_path=f"/nowhere/{uuid.uuid4()}", local_only=False)
            db.add(root)
            await db.flush()
            asset = Asset(
                root_id=root.id,
                full_path=f"{root.root_path}/IMG_0007.jpg",
                filename="IMG_0007.jpg",
                ext=".jpg",
                status=AssetStatus.INDEXED,
                extracted_text_preview=ordinary,
            )
            db.add(asset)
            await db.flush()
            for number, text in enumerate((ordinary, "Passport AB1234567")):
                db.add(AssetChunk(asset_id=asset.id, chunk_index=number, content=text))
            await db.commit()
        judged = await nodes.privacy_gate_node(
            {
                "asset_id": str(asset.id),
                "full_path": asset.full_path,
                "filename": asset.filename,
                "preview": ordinary,
                "is_image": True,
                "root_local_only": False,
                "candidates": [],
            }
        )
        assert judged["is_sensitive"]
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


def test_the_set_is_consistent() -> None:
    cases = {c.id: c.private for c in (*CASES, *WHOLE_FILES)}
    assert len(cases) == len(CASES) + len(WHOLE_FILES), "case ids must be unique"
    assert all(cases[case_id] for case_id in KNOWN_MISSED)
    assert not any(cases[case_id] for case_id in KNOWN_FALSE_ALARMS)
