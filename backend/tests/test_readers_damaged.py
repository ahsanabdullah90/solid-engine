"""Empty, cut, random, misnamed and nested files: each reader ends with a plain result."""

from __future__ import annotations

import io
import random
import zipfile
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path

import pytest
from reading_set import build

from app.services.readers import ReadResult, Reason, Segment, collect, read_parts
from app.services.readers.kinds import named_as, other_than_named

CNIC = "12345-1234567-1"
WORDS = "made-up words"
ENDINGS = (".docx", ".xlsx", ".pptx", ".pdf", ".eml", ".zip")


def _zip_bytes(name: str, data: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(name, data)
    return out.getvalue()


def _nested_zip() -> bytes:
    return _zip_bytes("inner.zip", _zip_bytes("deepest-name.txt", b"deepest-words"))


def _mail_with_attachment(path: Path, data: bytes, subtype: str, filename: str) -> None:
    message = EmailMessage()
    message["Subject"] = "made-up subject"
    message.set_content(WORDS)
    message.add_attachment(data, maintype="application", subtype=subtype, filename=filename)
    path.write_bytes(bytes(message))


SOUND: dict[str, Callable[[Path], object]] = {
    ".docx": lambda path: build.word([WORDS]).write(path),
    ".xlsx": lambda path: build.excel({"s": [[WORDS]]}).write(path),
    ".pptx": lambda path: build.slides([[WORDS]]).write(path),
    ".pdf": lambda path: build.pdf(path, [WORDS]),
    # The attachment is most of the mail, so half of the file ends inside it.
    ".eml": lambda path: _mail_with_attachment(path, b"x" * 3000, "octet-stream", "made-up.bin"),
    ".zip": lambda path: path.write_bytes(_zip_bytes("made-up.txt", b"made up")),
}


def _read(path: Path) -> tuple[ReadResult, str]:
    """The result, and every piece of text that was looked at, kept or not."""
    items = list(read_parts(path))
    seen = "\n".join(item.text for item in items if isinstance(item, Segment))
    return collect(items, lambda text: CNIC in text), seen


def _reasons(result: ReadResult) -> set[Reason]:
    return {skipped.reason for skipped in result.skipped}


@pytest.mark.parametrize("ending", ENDINGS)
def test_an_empty_file(ending: str, tmp_path: Path) -> None:
    path = tmp_path / f"file{ending}"
    path.write_bytes(b"")
    result, _ = _read(path)
    assert _reasons(result) == {Reason.DAMAGED}
    assert result.text == ""
    assert not result.complete and not result.text_complete


@pytest.mark.parametrize("ending", ENDINGS)
def test_random_bytes(ending: str, tmp_path: Path) -> None:
    path = tmp_path / f"file{ending}"
    path.write_bytes(random.Random(31).randbytes(4096))
    result, _ = _read(path)
    assert _reasons(result) == {Reason.DAMAGED}
    assert not result.complete and not result.text_complete


@pytest.mark.parametrize("ending", [".docx", ".xlsx", ".pptx", ".pdf", ".zip"])
def test_a_file_cut_in_half(ending: str, tmp_path: Path) -> None:
    path = tmp_path / f"file{ending}"
    SOUND[ending](path)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    result, _ = _read(path)
    assert _reasons(result) == {Reason.DAMAGED}
    assert result.text == ""
    assert not result.complete and not result.text_complete


def test_a_mail_cut_in_half_keeps_what_is_left(tmp_path: Path) -> None:
    path = tmp_path / "file.eml"
    SOUND[".eml"](path)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    result, _ = _read(path)
    assert _reasons(result) == {Reason.ATTACHMENT, Reason.DAMAGED}
    assert WORDS in result.text
    assert not result.complete and not result.text_complete


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (".pdf", "file.docx"),
        (".pdf", "file.xlsx"),
        (".pdf", "file.pptx"),
        (".docx", "file.pdf"),
        (".pdf", "file.eml"),
        (".pdf", "file.zip"),
    ],
)
def test_a_file_with_the_wrong_ending(content: str, name: str, tmp_path: Path) -> None:
    path = tmp_path / name
    SOUND[content](path)
    result, seen = _read(path)
    assert _reasons(result) == {Reason.WRONG_TYPE}
    assert seen == ""
    assert not result.complete and not result.text_complete


@pytest.mark.parametrize(
    ("package", "name"),
    [
        (build.word([CNIC]), "word.xlsx"),
        (build.word([CNIC]), "word.pptx"),
        (build.excel({"s": [[CNIC]]}), "excel.docx"),
        (build.excel({"s": [[CNIC]]}), "excel.pptx"),
        (build.slides([[CNIC]]), "slides.docx"),
        (build.slides([[CNIC]]), "slides.xlsx"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_an_office_file_under_another_office_ending(
    package: build.Package, name: str, tmp_path: Path
) -> None:
    path = tmp_path / name
    package.write(path)
    result, _ = _read(path)
    # Either the number is found, or the file does not count as read.
    assert result.private_found or not result.text_complete


@pytest.mark.parametrize(
    ("name", "reason", "text"),
    [
        ("file.docx", Reason.DAMAGED, ""),
        ("file.xlsx", Reason.DAMAGED, ""),
        ("file.pptx", Reason.DAMAGED, ""),
        ("file.pdf", Reason.WRONG_TYPE, ""),
        ("file.eml", Reason.WRONG_TYPE, ""),
        ("file.zip", Reason.NO_READER, "inner.zip"),
    ],
)
def test_a_zip_inside_a_zip(name: str, reason: Reason, text: str, tmp_path: Path) -> None:
    path = tmp_path / name
    path.write_bytes(_nested_zip())
    result, seen = _read(path)
    assert _reasons(result) == {reason}
    assert result.text == text
    assert "deepest" not in seen
    assert not result.complete and not result.text_complete


@pytest.mark.parametrize(
    ("package", "source", "name"),
    [
        (build.word([WORDS]), "word/document.xml", "file.docx"),
        (build.excel({"s": [[WORDS]]}), "xl/workbook.xml", "file.xlsx"),
        (build.slides([[WORDS]]), "ppt/slides/slide1.xml", "file.pptx"),
    ],
    ids=["word", "excel", "slides"],
)
def test_a_zip_inside_an_office_file(
    package: build.Package, source: str, name: str, tmp_path: Path
) -> None:
    package.add(
        "embeddings/inner.zip", _nested_zip(), "application/zip", source=source, kind="package"
    )
    path = tmp_path / name
    package.write(path)
    result, seen = _read(path)
    assert _reasons(result) == {Reason.ATTACHMENT}
    assert WORDS in result.text
    assert "deepest" not in seen
    assert result.text_complete and not result.complete


def test_a_zip_inside_a_zip_attached_to_a_mail(tmp_path: Path) -> None:
    path = tmp_path / "file.eml"
    _mail_with_attachment(path, _nested_zip(), "zip", "outer.zip")
    result, seen = _read(path)
    assert _reasons(result) == {Reason.ATTACHMENT}
    assert WORDS in result.text and "outer.zip" in result.text
    assert "deepest" not in seen
    assert result.text_complete and not result.complete


def test_an_office_file_of_another_kind_is_named(tmp_path: Path) -> None:
    path = tmp_path / "word.xlsx"
    build.word([WORDS]).write(path)
    assert other_than_named(path) == "a Word file"
    assert named_as(path) == "an Excel file"
