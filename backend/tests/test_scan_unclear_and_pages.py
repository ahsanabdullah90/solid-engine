"""A page read too badly is not kept as words; a scanned PDF's passages keep their page."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from test_page_ocr import _pdf, _read, _Reader, _scanned, _use

from app.modules.cloud_storage import routes_cloud
from app.services import ocr
from app.services.extractors import chunk_pdf_pages
from app.services.readers import scan
from app.services.readers.items import Reason

WORDS = "the quick report about the garden wall"


@pytest.mark.parametrize(("sure", "kept"), [(49.0, False), (50.0, True), (96.0, True)])
def test_a_page_read_too_badly_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sure: float, kept: bool
) -> None:
    _use(monkeypatch, _Reader(WORDS, sure=sure))

    result = _read(_pdf(tmp_path, _scanned("x")))

    assert (WORDS in result.text) is kept
    assert (result.read_by is not None) is kept
    if not kept:
        assert [s.reason for s in result.skipped][-1] == Reason.NEEDS_OCR
        assert not result.text_complete


def test_a_private_number_on_a_badly_read_page_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader("account IBAN GB82 WEST 1234 5698 7654 32", sure=20.0))

    result = _read(_pdf(tmp_path, _scanned("x")))

    assert result.private_found and "IBAN" not in result.text


def test_a_reader_that_does_not_say_how_sure_it_is_keeps_its_words() -> None:
    assert not scan.too_unclear(None) and not scan.too_unclear([])


class _Sure:
    """Like Tesseract: the text of each page and how sure it is, page by page."""

    name = "tesseract"
    label = "Tesseract"
    gives_certainty = True

    def __init__(self, *pages: tuple[str, float]) -> None:
        self.pages = list(pages)

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float]]:
        text, sure = self.pages.pop(0)
        return text, [sure] * len(text.split())


def _two_pages(folder: Path) -> Path:
    return _pdf(folder, _scanned("a"), _scanned("b"))


async def test_a_scanned_pdf_keeps_the_page_of_each_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("first page", 95), ("second", 95)))

    outcome = await ocr.read_scanned(_two_pages(tmp_path))

    assert outcome.pages == ((1, "first page"), (2, "second"))
    assert [c.page_number for c in chunk_pdf_pages(list(outcome.pages))] == [1, 2]


@pytest.mark.parametrize(
    ("second", "source", "pages"),
    [(95, "tesseract", ((2, "good words"),)), (30, "ocr_unclear", ())],
)
async def test_pages_read_too_badly_are_left_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second: float,
    source: str,
    pages: tuple[tuple[int, str], ...],
) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("rubbish", 30), ("good words", second)))

    outcome = await ocr.read_scanned(_two_pages(tmp_path))

    assert (outcome.source, outcome.pages) == (source, pages)


async def test_a_photo_read_too_badly_stores_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Image.new("RGB", (1200, 400), "white").save(tmp_path / "photo.png")
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("oro 7a", 30)))

    outcome = await ocr.read_scanned(tmp_path / "photo.png")

    assert (outcome.text, outcome.source) == ("", ocr.SOURCE_UNCLEAR)


def test_upload_says_the_text_could_not_be_read() -> None:
    from app.db.models import Asset

    asset = Asset(ext=".png", text_source=ocr.SOURCE_UNCLEAR, size_bytes=10)

    reason = routes_cloud._not_read_in_full(asset, "", 0)

    assert reason == "the text in it could not be read well enough"
