"""Reading scans and photos with whichever reader this computer has."""

from __future__ import annotations

import platform
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.services import ocr
from app.services.ocr import read_scanned

LINES = ["WATER BILL - March 2026", "Amount due: 38.50 EUR", "Due date: 14 April 2026"]


def _bill(path: Path) -> Image.Image:
    try:
        font = ImageFont.truetype("arial.ttf", 40)
    except OSError:
        font = ImageFont.load_default()
    image = Image.new("RGB", (1400, 450), "white")
    draw = ImageDraw.Draw(image)
    for number, line in enumerate(LINES):
        draw.text((60, 60 + number * 110), line, fill="black", font=font)
    if path.suffix == ".pdf":
        image.convert("L").save(path, resolution=150)  # a PDF that is only a picture
    else:
        image.save(path)
    return image


class FakeReader:
    name = "fake"
    label = "Fake reader"

    def __init__(self, text: str = "read text", fail: bool = False) -> None:
        self.text, self.fail = text, fail

    def read(self, images: list[Path]) -> list[str]:
        if self.fail:
            raise RuntimeError("broken")
        assert all(p.is_file() for p in images)
        return [self.text for _ in images]


@pytest.fixture
def no_docling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)


def test_the_pictures_read_from_a_photo_and_a_scanned_pdf(tmp_path: Path) -> None:
    _bill(tmp_path / "bill.png")
    _bill(tmp_path / "scan.pdf")
    tiny = tmp_path / "tiny.png"
    Image.new("RGB", (300, 100), "white").save(tiny)

    assert [(n, i.size) for n, i in ocr._numbered_pages(tmp_path / "bill.png")] == [
        (1, (1400, 450))
    ]
    assert len(ocr._numbered_pages(tmp_path / "scan.pdf")) == 1
    assert max(ocr._numbered_pages(tiny)[0][1].size) == 600  # small screenshots are enlarged
    assert ocr._numbered_pages(tmp_path / "notes.txt") == []


@pytest.mark.parametrize(
    ("reader", "source", "text"),
    [
        (FakeReader("Amount due"), "fake", "Amount due"),
        (FakeReader("   "), ocr.SOURCE_NO_TEXT, ""),
        (FakeReader(fail=True), ocr.SOURCE_FAILED, ""),
        (None, ocr.SOURCE_WAITING, ""),
    ],
)
async def test_read_scanned_reports_which_reader_was_used(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_docling: None,
    reader: FakeReader | None,
    source: str,
    text: str,
) -> None:
    _bill(tmp_path / "scan.pdf")
    monkeypatch.setattr(ocr, "light_engine", lambda: reader)
    outcome = await read_scanned(tmp_path / "scan.pdf")
    assert (outcome.source, outcome.text) == (source, text)


@pytest.mark.skipif(
    platform.system() != "Windows" or not ocr.windows_ocr_available(),
    reason="Needs Windows with a text-recognition language.",
)
async def test_windows_built_in_reader_reads_a_scanned_pdf(
    tmp_path: Path, no_docling: None
) -> None:
    _bill(tmp_path / "scan.pdf")
    outcome = await read_scanned(tmp_path / "scan.pdf")
    assert outcome.source == "windows_ocr"
    assert "WATER BILL" in outcome.text
    assert "38.50" in outcome.text
