"""Files that were read wrongly or not at all (text encodings, long lines, big files, mail)."""

from __future__ import annotations

import time
import uuid
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from app.services import extractors, ocr, read_result
from app.services.privacy import detect_sensitivity
from app.services.readers import collect, read_parts
from app.services.readers.items import Limits, Part, Reason, Segment, Skipped
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult
from app.workers import arq_worker
from app.workers.gpu_service import gpu_manager

PRIVATE = "Passport number AB1234567 of the holder"


def _private(text: str) -> bool:
    return detect_sensitivity("", "", text, False)


def test_a_heading_line_full_of_spaces_is_read_at_once() -> None:
    began = time.perf_counter()
    chunks = extractors.chunk_markdown_text("# a" + " " * 20_000 + "b\ntext\n## Two ##\nmore")
    assert time.perf_counter() - began < 1
    assert [c.heading for c in chunks][-1] == "Two"


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_a_utf16_text_file_is_read_and_checked(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "note.txt"
    path.write_bytes(f"{PRIVATE}\r\nsecond line".encode(encoding))

    result = collect(read_parts(path), _private)

    assert result.private_found and result.complete and "second line" in result.text
    assert "\x00" not in result.text
    assert extractors._extract_plain_text(path).startswith("Passport")


def test_no_nul_reaches_what_is_stored(tmp_path: Path) -> None:
    result = collect([Segment(Part.BODY, "a\x00b")], _private)
    assert result.text == "ab"


def test_text_beyond_what_is_kept_is_noted_and_still_checked() -> None:
    pieces = [Segment(Part.BODY, "x" * 90), Segment(Part.BODY, PRIVATE)]
    result = collect(pieces, _private, keep_chars=50)
    assert result.private_found and result.complete
    assert [s.reason for s in result.skipped] == [Reason.CUT]


def test_a_page_to_read_is_named_after_many_small_pictures() -> None:
    notes = [Skipped(Part.PICTURE, Reason.PICTURE, page) for page in range(1, 100)]
    notes += [Skipped(Part.BODY, Reason.DAMAGED, page) for page in range(1, 100)]
    notes.append(Skipped(Part.PICTURE, Reason.NEEDS_OCR, 120))

    result = collect(notes, _private)

    assert [s.number for s in result.skipped if s.reason == Reason.NEEDS_OCR] == [120]
    assert sum(s.reason == Reason.PICTURE for s in result.skipped) == 1
    assert len(result.skipped) <= 52


def _mail(path: Path, plain: str | None, html: str, *, alternative: bool = True) -> str:
    message = EmailMessage()
    message["Subject"] = "hello"
    if alternative:
        message.set_content(plain or "")
        message.add_alternative(html, subtype="html")
    else:
        message.set_content(html, subtype="html")
        message.add_attachment(
            (plain or "").encode(), maintype="text", subtype="plain", filename="note.txt"
        )
    path.write_bytes(bytes(message))
    return collect(read_parts(path), _private).text


def test_an_html_body_is_kept_when_the_plain_version_is_only_a_footer(tmp_path: Path) -> None:
    body = "<p>The roof repair will cost forty thousand and starts in May.</p>"
    path = tmp_path / "m.eml"
    assert "forty thousand" in _mail(path, "Sent from my phone", body)
    same = "The roof repair will cost forty thousand and starts in May."
    assert _mail(path, same, body).count("forty thousand") == 1
    assert "forty thousand" in _mail(path, "a footer", body, alternative=False)


def test_every_page_of_a_tiff_scan_is_looked_at(tmp_path: Path) -> None:
    path = tmp_path / "scan.tif"
    pages = [Image.new("L", (60, 60), shade) for shade in (0, 120, 255)]
    pages[0].save(path, save_all=True, append_images=pages[1:])
    assert [number for number, _ in ocr._numbered_pages(path)] == [1, 2, 3]


def _no_memory(path: Path, limits: object) -> None:
    raise MemoryError


def test_running_out_of_memory_is_not_called_damage(tmp_path: Path) -> None:
    path = tmp_path / "big.txt"
    path.write_text("words", encoding="utf-8")
    reader = ReaderProcess(_no_memory)  # type: ignore[arg-type]
    try:
        assert reader.read(path) is None and reader.read(path) is None
        third = reader.read(path)
    finally:
        reader.close()
    assert third is not None and [s.reason for s in third.skipped] == [Reason.NO_MEMORY]


def test_a_fast_pdf_reading_past_its_time_is_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = ReadResult("", False, (Skipped(Part.BODY, Reason.TIMEOUT),), False, False)
    monkeypatch.setattr(extractors.pdf_process, "read", lambda *a, **k: slow)
    with pytest.raises(extractors.TooSlow):
        extractors.extract_content_cpu(tmp_path / "a.pdf", asset_id="1")


class _Redis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.queued: list[str] = []

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> None:
        return None

    async def delete(self, key: str) -> None:
        self.counts.pop(key, None)

    async def enqueue_job(self, name: str, *args: object, **_: object) -> None:
        self.queued.append(name)

    async def get(self, key: str) -> int | None:
        return self.counts.get(key)


async def test_a_slow_file_is_named_after_three_tries_and_waits_behind_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named: list[str] = []

    async def set_aside(asset_id: object, what: str) -> None:
        named.append(what)

    monkeypatch.setattr(arq_worker, "_set_aside", set_aside)
    redis = _Redis()
    slow, other = uuid.uuid4(), uuid.uuid4()
    for _ in range(2):
        assert (await arq_worker._too_slow({"redis": redis}, slow))["status"] == "slow"
    assert await arq_worker._tried_last({"redis": redis}, [slow, other]) == [other, slow]
    assert not named
    # One order for both counts: the slow file twice, the other began once and never ended.
    third = uuid.uuid4()
    redis.counts[arq_worker.BEGUN_KEY.format(other)] = 1
    order = await arq_worker._tried_last({"redis": redis}, [slow, other, third])
    assert order == [third, other, slow]
    del redis.counts[arq_worker.BEGUN_KEY.format(other)]

    assert (await arq_worker._too_slow({"redis": redis}, slow))["error_code"] == "TOO_SLOW"
    assert named == ["Reading it takes too long."] and not redis.counts


def _good_pdf(path: Path) -> Path:
    from test_upload_read_check import pdf

    return pdf(path, "Invoice for paint", "Second page")


def test_the_real_child_reads_a_pdf_and_passes_over_a_bad_page(tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, NumberObject

    good = _good_pdf(tmp_path / "good.pdf")
    writer = PdfWriter(clone_from=PdfReader(str(good)))
    writer.pages[0][NameObject("/Contents")] = NumberObject(5)  # not a page's content at all
    bad = tmp_path / "bad.pdf"
    writer.write(bad)
    reader = ReaderProcess(extractors._fast_pdf_job)
    try:
        whole: Any = reader.read(good, limits=Limits(ocr_pages=0))
        partly: Any = reader.read(bad, limits=Limits(ocr_pages=0))
    finally:
        reader.close()
    assert "Invoice for paint" in whole[0] and whole[1] == 2
    assert "Second page" in partly[0] and "Invoice" not in partly[0] and partly[1] == 2


def test_out_of_memory_in_the_fast_pdf_reading_is_not_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise MemoryError

    monkeypatch.setattr(extractors, "PdfReader", full)
    with pytest.raises(MemoryError):
        extractors._extract_pdf_pages(tmp_path / "a.pdf")


def test_closing_the_app_is_not_a_slow_try(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extractors.pdf_process, "read", lambda *a, **k: None)
    monkeypatch.setattr(extractors.pdf_process, "_closed", True)
    with pytest.raises(extractors.Stopped):
        extractors.extract_content_cpu(tmp_path / "a.pdf", asset_id="1")


def test_a_very_large_word_file_is_not_unpacked_for_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zipfile

    path = tmp_path / "big.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as packed:
        packed.writestr("word/document.xml", "<a>" + "x" * 5_000 + "</a>")
    monkeypatch.setattr(extractors, "Limits", lambda: Limits(part_bytes=1_000))
    with pytest.raises(ValueError, match="too large"):
        extractors.words_outside_text(path)


class _Pages:
    """A reader that finds something private only on the last page it is shown."""

    name, label, gives_certainty = "tesseract", "Test reader", False

    def read(self, files: list[Path]) -> list[str]:
        return ["plain words"] * (len(files) - 1) + [PRIVATE]


def _tiff(path: Path, pages: int) -> Path:
    images = [Image.new("L", (40, 40), 200) for _ in range(pages)]
    images[0].save(path, save_all=True, append_images=images[1:])
    return path


@pytest.mark.parametrize("pages", [3, ocr.MAX_PAGES + 2])
async def test_the_last_tiff_page_is_checked_and_a_longer_scan_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: int
) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", _Pages)

    outcome = await ocr.read_scanned(_tiff(tmp_path / "scan.tif", pages))

    cut = pages > ocr.MAX_PAGES
    assert outcome.private and outcome.text.startswith(ocr.SCAN_CUT) == cut
    asset = SimpleNamespace(
        status=None, private_found=False, sha256=None, extracted_text_preview=outcome.text
    )
    asset.full_path = str(tmp_path / "scan.tif")
    assert (read_result.why_text_stays(asset) is not None) == cut  # type: ignore[arg-type]


async def test_everything_docling_read_is_checked_before_it_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def read(path: object) -> str:
        return "word " * 10_000 + PRIVATE

    monkeypatch.setattr(ocr, "docling_usable", lambda: True)
    monkeypatch.setattr(gpu_manager, "run_docling_ocr", read)

    outcome = await ocr.read_scanned(tmp_path / "scan.png")

    assert outcome.private and outcome.text.startswith(ocr.SCAN_CUT)
    assert len(outcome.text) == ocr.MAX_KEPT_CHARS and "AB1234567" not in outcome.text
