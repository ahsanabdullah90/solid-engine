"""Pages that are pictures are read one by one, and count as read only when words came out."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reading_set.build import _text_page as text_pdf

from app.services import ocr
from app.services.privacy import detect_sensitivity
from app.services.readers import read_parts, scan
from app.services.readers.items import Limits, Part, Reason, Skipped
from app.services.readers.result import ReadResult, collect

IBAN = "GB82 WEST 1234 5698 7654 32"


class _Reader:
    name = "tesseract"

    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)
        self.sizes: list[tuple[int, int]] = []

    def read(self, images: list[Path], timeout: float | None = None) -> list[str]:
        with Image.open(images[0]) as picture:
            self.sizes.append(picture.size)
        return [self.texts.pop(0)]


def _scanned(words: str) -> bytes:
    """One page that is only a picture."""
    picture = Image.new("RGB", (1200, 400), "white")
    draw = ImageDraw.Draw(picture)
    draw.text((40, 120), words, fill="black", font=ImageFont.load_default(size=56))
    out = io.BytesIO()
    picture.save(out, "PDF", resolution=150)
    return out.getvalue()


def _pdf(folder: Path, *pages: bytes) -> Path:
    writer = PdfWriter()
    for page in pages:
        writer.add_page(PdfReader(io.BytesIO(page)).pages[0])
    path = folder / "file.pdf"
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def _read(path: Path, **limits: object) -> ReadResult:
    return collect(
        read_parts(path, limits=Limits(**limits)),  # type: ignore[arg-type]
        lambda text: detect_sensitivity("", "", text, False),
    )


def _use(monkeypatch: pytest.MonkeyPatch, reader: object) -> None:
    monkeypatch.setattr(scan, "engine", lambda: reader)


def test_a_scanned_page_behind_a_letter_is_found_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader(f"Please pay into account IBAN {IBAN}"))
    path = _pdf(tmp_path, text_pdf("Dear Sam, see the next page."), _scanned("account"))

    result = _read(path)

    assert result.private_found and IBAN in result.text and result.read_by == "tesseract"
    assert result.text_complete
    assert not result.complete  # a picture can show more than its words: never uploaded whole
    assert result.skipped == (Skipped(Part.PICTURE, Reason.PICTURE, 2),)


@pytest.mark.parametrize(
    "scraps",
    ["", "}| l. ~ ;; '", "a | ! i . , : e", "Jlc Lrn Pqt Vbx Kdf Zzt Mnr"],
)
def test_a_page_that_gives_no_words_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scraps: str
) -> None:
    _use(monkeypatch, _Reader(scraps))

    result = _read(_pdf(tmp_path, _scanned("something")))

    assert not result.text_complete and result.read_by is None
    assert result.skipped == (Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),)


def test_a_page_past_the_limit_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _Reader("first page words", "never asked"))

    result = _read(_pdf(tmp_path, _scanned("one"), _scanned("two")), ocr_pages=1)

    assert not result.text_complete
    assert Skipped(Part.PICTURE, Reason.NEEDS_OCR, 2) in result.skipped


def test_a_reader_that_fails_leaves_the_page_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader())  # raises: nothing to give

    result = _read(_pdf(tmp_path, _scanned("one")))

    assert not result.text_complete
    assert result.skipped == (Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),)


def test_a_blank_page_has_nothing_to_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _Reader())
    path = _pdf(tmp_path, text_pdf("A letter about the garden."), _scanned(""))

    assert _read(path).text_complete


def test_a_huge_page_is_drawn_no_larger_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = _Reader("garden shed roof")
    _use(monkeypatch, reader)
    picture = Image.new("RGB", (3000, 1500), "white")
    ImageDraw.Draw(picture).rectangle((10, 10, 900, 900), fill="black")
    out = io.BytesIO()
    picture.save(out, "PDF", resolution=30)  # a page 100 inches wide

    _read(_pdf(tmp_path, out.getvalue()))

    assert max(reader.sizes[0]) <= scan.MAX_SIDE


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")
def test_a_real_reader_reads_a_scanned_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, ocr.TesseractOcr())

    result = _read(_pdf(tmp_path, _scanned("Garden shed insurance 2027")))

    assert "insurance" in result.text and result.text_complete
