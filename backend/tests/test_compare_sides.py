"""Comparing two files: each side's whole text is shown, or what is missing is said."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from reading_set import build

from app.db.models import DuplicateMatchType
from app.modules.duplicates import side_text as sides
from app.modules.duplicates.dedup import pdf_of
from app.services.asset_files import compute_unified_diff

NEAR = DuplicateMatchType.NEAR_TEXT


def _asset(**fields):
    return SimpleNamespace(**{"extracted_text_preview": None, **fields})


async def test_a_word_file_and_its_pdf_read_as_the_same_sentences(tmp_path: Path):
    words = "The rent is due on the first. The keys are with the guard."
    build.word([words]).write(tmp_path / "lease.docx")
    build.pdf(tmp_path / "lease.pdf", [words])
    word = await sides.side_text(_asset(), tmp_path / "lease.docx")
    pdf = await sides.side_text(_asset(), tmp_path / "lease.pdf")
    assert word.complete and pdf.complete and not word.notes and not pdf.notes
    assert sides.as_sentences(word.text) == sides.as_sentences(pdf.text)
    assert "%PDF" not in pdf.text


async def test_texts_that_differ_only_far_down_are_seen_to_differ(tmp_path: Path):
    same = "a line that is the same in both\n" * 300  # past the 4,000 characters kept for search
    (tmp_path / "a.txt").write_text(same + "pay 100", encoding="utf-8")
    (tmp_path / "b.txt").write_text(same + "pay 900", encoding="utf-8")
    a = await sides.side_text(_asset(), tmp_path / "a.txt")
    b = await sides.side_text(_asset(), tmp_path / "b.txt")
    assert "+pay 900" in compute_unified_diff(a.text, b.text)["lines"]


async def test_a_text_longer_than_the_limit_says_so_and_is_never_complete(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(sides, "COMPARE_CHARS", 100)
    (tmp_path / "long.txt").write_text("word " * 100, encoding="utf-8")
    side = await sides.side_text(_asset(), tmp_path / "long.txt")
    assert len(side.text) == 100 and not side.complete
    assert "Only the first 100 characters" in side.notes[0]


async def test_a_pdf_with_a_page_of_pictures_says_it_was_not_read(tmp_path: Path):
    build.pdf(tmp_path / "scan.pdf", ["a covering letter", None])
    side = await sides.side_text(_asset(), tmp_path / "scan.pdf")
    assert not side.complete
    assert any("Not read" in note for note in side.notes)


@pytest.mark.parametrize("name", ["empty.txt", "film.mp4", "photo.jpg"])
async def test_a_side_with_nothing_to_show_says_why(tmp_path: Path, name: str):
    (tmp_path / name).write_bytes(b"")
    side = await sides.side_text(_asset(), tmp_path / name)
    assert side.text == "" and side.notes


async def test_text_read_from_a_picture_is_never_called_complete(tmp_path: Path):
    side = await sides.side_text(_asset(extracted_text_preview="TOTAL 40"), tmp_path / "a.png")
    assert side.text == "TOTAL 40" and not side.complete and side.notes


def test_which_pairs_are_a_file_and_its_pdf():
    assert pdf_of(NEAR, ["a.docx", "a.pdf"]) == "Word"
    assert pdf_of(NEAR, ["a.PDF", "a.XLSX"]) == "Excel"
    assert pdf_of(NEAR, ["a.pdf", "a.pptx"]) == "PowerPoint"
    assert pdf_of(NEAR, ["a.pdf", "b.pdf"]) is None
    assert pdf_of(NEAR, ["a.docx", "a.pdf", "a (1).pdf"]) is None
    assert pdf_of(DuplicateMatchType.EXACT, ["a.docx", "a.pdf"]) is None
