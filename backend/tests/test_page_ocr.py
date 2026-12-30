"""Pages that are pictures are read one by one, and count as read only when words came out."""

from __future__ import annotations

import io
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reading_set.build import _text_page as text_pdf

from app.config import settings
from app.services import ocr, read_result
from app.services.privacy import detect_sensitivity
from app.services.readers import read_parts, scan
from app.services.readers.items import Limits, Part, Reason, Skipped
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult, collect
from app.workers import arq_worker

IBAN = "GB82 WEST 1234 5698 7654 32"


class _Reader:
    name = "tesseract"

    def __init__(self, *texts: str, sure: float | None = 96.0) -> None:
        self.texts = list(texts)
        self.sure = sure
        self.sizes: list[tuple[int, int]] = []

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float] | None]:
        with Image.open(image) as picture:
            self.sizes.append(picture.size)
        text = self.texts.pop(0)
        if self.sure is None:
            return text, None
        return text, [self.sure] * len(text.split())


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


@pytest.mark.parametrize("certainty", [50.0, 59.0, 89.0, None])
def test_a_page_the_reader_is_not_sure_of_counts_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, certainty: float | None
) -> None:
    _use(monkeypatch, _Reader("garden shed roof", sure=certainty))

    result = _read(_pdf(tmp_path, _scanned("one")))

    assert not result.text_complete
    assert result.text == "garden shed roof"  # still found by search
    assert result.skipped == (Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),)


def test_one_unreadable_page_among_good_ones_keeps_the_file_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader("the garden shed", "}| l. ~", "the roof of it"))

    result = _read(_pdf(tmp_path, _scanned("a"), _scanned("b"), _scanned("c")))

    assert not result.text_complete
    assert Skipped(Part.PICTURE, Reason.NEEDS_OCR, 2) in result.skipped
    assert "shed" in result.text and "roof" in result.text


def test_a_private_word_only_on_a_page_the_reader_doubts_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader(f"account IBAN {IBAN}", sure=30.0))

    assert _read(_pdf(tmp_path, text_pdf("See overleaf."), _scanned("a"))).private_found


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Pay into IBAN GB82 WEST 1234", "5698 7654 32 by Friday"),
        ("Please find your bank", "statement attached"),
        ("Card number 4111 1111", "1111 1111 expires soon"),
    ],
)
def test_private_words_split_over_two_pages_are_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    _use(monkeypatch, _Reader(first, second))

    assert _read(_pdf(tmp_path, _scanned("a"), _scanned("b"))).private_found


def test_pale_print_is_never_taken_for_a_blank_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader(""))  # the reader makes nothing of it
    picture = Image.new("RGB", (1200, 400), "white")
    ImageDraw.Draw(picture).text(
        (40, 120), "account 123", fill=(240, 240, 240), font=ImageFont.load_default(size=56)
    )
    out = io.BytesIO()
    picture.save(out, "PDF", resolution=150, quality=95)

    result = _read(_pdf(tmp_path, out.getvalue()))

    assert not result.text_complete
    assert result.skipped == (Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),)


def _leaves_a_picture_and_hangs(path: Path, limits: Limits) -> ReadResult | None:
    scan.PAGES_DIR = path.parent / "pages-of-the-app"  # this child only
    with scan.picture_folder() as folder:
        (folder / "page.png").write_bytes(b"a private page")
        path.write_text("drawn")
        time.sleep(60)
    return None


def test_a_killed_reader_leaves_no_picture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "PAGES_DIR", tmp_path / "pages-of-the-app")
    # The parent removes the child's folder by its number, in the same place.
    child = ReaderProcess(_leaves_a_picture_and_hangs, seconds=15)
    drawn = tmp_path / "drawn.txt"
    try:
        result = child.read(drawn)
    finally:
        child.close()

    assert drawn.exists() and result is not None and not result.text_complete
    assert not list(scan.PAGES_DIR.rglob("*.png"))


def test_a_start_removes_only_what_the_app_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A person's own "pages" folder beside the place they chose for thumbnails.
    monkeypatch.setattr(settings, "thumbnail_cache_dir", str(tmp_path / "thumbs"))
    theirs = tmp_path / "pages" / "1234" / "page-notes" / "page1.png"
    monkeypatch.setattr(scan, "PAGES_DIR", tmp_path / "app" / "pages")
    left = scan.PAGES_DIR / "1234" / "page-abc" / "page.png"
    stranger = scan.PAGES_DIR / "holiday" / "page.png"
    beside = scan.PAGES_DIR / "1234" / "letter.txt"
    for path in (theirs, left, stranger, beside):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"made up")

    scan.clear_pictures()  # as the worker does when it starts

    assert not left.parent.exists()
    assert theirs.exists() and stranger.exists() and beside.exists()


def test_a_start_does_not_follow_a_link_out_of_the_app_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = tmp_path / "theirs" / "page-abc" / "page.png"
    theirs.parent.mkdir(parents=True)
    theirs.write_bytes(b"made up")
    monkeypatch.setattr(scan, "PAGES_DIR", tmp_path / "app" / "pages")
    scan.PAGES_DIR.mkdir(parents=True)
    try:
        (scan.PAGES_DIR / "1234").symlink_to(tmp_path / "theirs", target_is_directory=True)
    except OSError:
        pytest.skip("this computer does not allow links")

    scan.clear_pictures()

    assert theirs.exists()


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")
def test_a_real_reader_reads_a_scanned_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, ocr.TesseractOcr())

    result = _read(_pdf(tmp_path, _scanned("Garden shed insurance 2027")))

    assert "insurance" in result.text and result.text_complete and not result.complete


async def test_a_quick_reading_leaves_the_pages_to_be_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    async def read_and_keep(asset: object, *, pages: bool = True) -> ReadResult:
        asked.append(pages)
        asset.reader_version = "current"  # type: ignore[attr-defined]
        return ReadResult(
            text="",
            private_found=False,
            skipped=(Skipped(Part.PICTURE, Reason.NEEDS_OCR, 1),),
            complete=False,
            text_complete=False,
        )

    monkeypatch.setattr(read_result, "read_and_keep", read_and_keep)
    asset = SimpleNamespace(id=1, reader_version=None)

    await arq_worker._read_whole_file(asset, quick=True)  # type: ignore[arg-type]
    assert asked == [False] and asset.reader_version is None

    await arq_worker._read_whole_file(asset)  # type: ignore[arg-type]
    assert asked == [False, True] and asset.reader_version == "current"
