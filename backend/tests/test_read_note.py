"""What the file list says about a reading that left something out."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db.models import AssetStatus
from app.services.read_result import READER_VERSION, read_note


def _asset(path: Path, *reasons: str, **more: object) -> SimpleNamespace:
    values = {
        "full_path": str(path),
        "status": AssetStatus.INDEXED,
        "sha256": "a",
        "read_sha256": "a",
        "reader_version": READER_VERSION,
        "read_skipped": [{"part": "file", "number": None, "reason": r} for r in reasons],
    }
    return SimpleNamespace(**{**values, **more})


@pytest.mark.parametrize(
    ("name", "head", "said"),
    [
        (
            "a.pdf",
            b"MZ\x90\x00\x00",
            "Only its name can be found: this file is a program, not a PDF.",
        ),
        ("a.docx", b"%PDF-1.7", "Only its name can be found: this file is a PDF, not a Word file."),
    ],
)
def test_a_file_that_is_something_else_is_named(
    tmp_path: Path, name: str, head: bytes, said: str
) -> None:
    (tmp_path / name).write_bytes(head)

    assert read_note(_asset(tmp_path / name, "wrong_type")) == said


def test_a_file_that_cannot_be_looked_at_is_not_given_a_kind(tmp_path: Path) -> None:
    assert read_note(_asset(tmp_path / "gone.pdf", "wrong_type")) == (
        "Only its name can be found: this file is not what its name says."
    )


def test_parts_left_out_are_named_and_ordinary_ones_are_not(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"

    assert read_note(_asset(path, "picture", "password")) == (
        "Not read in full: parts locked with a password."
    )
    assert read_note(_asset(path, "picture", "macros", "attachment")) is None
    assert read_note(_asset(path)) is None


def test_an_old_or_stale_reading_says_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.pdf"

    assert read_note(_asset(path, "password", sha256="changed")) is None
    assert read_note(_asset(path, "password", reader_version="1")) is None
    assert read_note(_asset(path, "password", status=AssetStatus.MISSING)) is None
