"""Searched text from the whole-file reader says which part, sheet or slide it came from."""

from __future__ import annotations

from pathlib import Path

import pytest
from reading_set.build import excel, mail, slides

from app.services.extractors import chunks_from_reading, extract_content_cpu
from app.services.readers.items import Limits
from app.services.readers.process import read_whole


def _places(path: Path) -> dict[str | None, str]:
    whole = read_whole(path, Limits())
    assert whole is not None
    found: dict[str | None, str] = {}
    for chunk in chunks_from_reading(whole):
        found[chunk.heading] = found.get(chunk.heading, "") + chunk.content
    return found


def test_slides_and_sheets_are_named(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    slides([["First roses"], ["Second tulips"]], notes="Water them").write(deck)
    places = _places(deck)
    assert "roses" in places["Slide 1"] and "tulips" in places["Slide 2"]

    book = tmp_path / "book.xlsx"
    excel({"Seeds": [["Carrot"]], "Tools": [["Spade"]]}).write(book)
    places = _places(book)
    assert "Carrot" in places["Sheet 1"] and "Spade" in places["Sheet 2"]


def test_a_file_the_reader_cannot_open_is_never_parsed_here(tmp_path: Path) -> None:
    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"not a zip at all")
    found = extract_content_cpu(broken, asset_id="x", thumbnail_cache_dir=tmp_path)
    assert found.text == "" and not found.chunks
    whole = read_whole(broken, Limits())
    assert whole is not None and not whole.text_complete and not chunks_from_reading(whole)


def _secret_in(part: str, path: Path) -> None:
    secret = "Passport number X1234567"
    if part == "hidden-sheet":
        excel({"Seeds": [["Carrot"]], "Old": [[secret]]}, hidden=("Old",)).write(path)
    elif part == "cell-comment":
        excel({"Seeds": [["Carrot"]]}, comment=secret).write(path)
    elif part == "slide-notes":
        slides([["Roses"]], notes=secret).write(path)
    elif part == "slide-comment":
        slides([["Roses"]], comment=secret).write(path)
    elif part == "mail-subject":
        mail(path, subject=secret, body="Hello.")
    elif part == "mail-other-header":
        mail(path, subject="Hello", body="Hello.")
        path.write_bytes(f"X-Note: {secret}\n".encode() + path.read_bytes())


@pytest.mark.parametrize(
    ("part", "name"),
    [
        ("hidden-sheet", "a.xlsx"),
        ("cell-comment", "a.xlsx"),
        ("slide-notes", "a.pptx"),
        ("slide-comment", "a.pptx"),
        ("mail-subject", "a.eml"),
        ("mail-other-header", "a.eml"),
    ],
)
def test_the_private_check_covers_what_is_not_in_plain_sight(
    tmp_path: Path, part: str, name: str
) -> None:
    path = tmp_path / name
    _secret_in(part, path)
    whole = read_whole(path, Limits())
    assert whole is not None and whole.private_found


@pytest.mark.parametrize(
    ("name", "broken"),
    [("a.xlsx", "xl/worksheets/sheet2.xml"), ("a.pptx", "ppt/slides/slide2.xml")],
)
def test_a_sheet_or_slide_that_cannot_be_read_counts_as_missing_text(
    tmp_path: Path, name: str, broken: str
) -> None:
    path = tmp_path / name
    made = (
        excel({"Seeds": [["Carrot"]], "Tools": [["Spade"]]})
        if name.endswith("xlsx")
        else slides([["Roses"], ["Tulips"]])
    )
    made.parts[broken] = b"<not closed"
    made.write(path)
    whole = read_whole(path, Limits())
    assert whole is not None and not whole.text_complete
