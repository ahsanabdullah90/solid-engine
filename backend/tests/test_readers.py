"""The file readers (phase 6A): everything in a file is read, or reported as skipped."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.annotations import FreeText
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    TextStringObject,
)
from reading_set import build
from reading_set.samples import SAMPLES, Sample

from app.services.extractors import TEXT_EXTENSIONS
from app.services.readers import (
    Limits,
    Part,
    ReadResult,
    Reason,
    Segment,
    Skipped,
    collect,
    read_parts,
    supported,
)
from app.services.readers.result import KEEP_CHARS

READABLE = [s for s in SAMPLES if s.id != "zip"]

CNIC = "12345-1234567-1"


def _read(path: Path, limits: Limits | None = None) -> tuple[ReadResult, str]:
    """The result, and every piece of text that was looked at, kept or not."""
    items = list(read_parts(path, limits=limits))
    seen = "\n".join(item.text for item in items if isinstance(item, Segment))
    return collect(items, lambda text: CNIC in text), seen


def _reasons(result: ReadResult) -> set[Reason]:
    return {skipped.reason for skipped in result.skipped}


def _word(tmp_path: Path, body: list[str] | None = None, **parts) -> build.Package:
    return build.word(body or ["ordinary"], **parts)


def _saved(package: build.Package, tmp_path: Path, name: str = "file.docx") -> Path:
    path = tmp_path / name
    package.write(path)
    return path


@pytest.mark.parametrize("sample", READABLE, ids=[s.id for s in READABLE])
def test_every_part_of_the_reading_set_is_read(sample: Sample, tmp_path: Path) -> None:
    path = tmp_path / sample.name
    sample.make(path)
    result, seen = _read(path)
    # A long file is checked to its end; only its start is kept.
    looked_at = seen if sample.id == "long-text" else result.text
    missed = [part for part, words in sample.expect.items() if words not in looked_at]
    assert not missed
    assert result.text_complete


# ----------------------------------------------------------------- Excel values
def test_values_come_out_as_excel_shows_them(tmp_path: Path) -> None:
    book = build.excel(
        {
            "s": [
                [1234512345671, ("s1", 1234512345671), ("s2", 46384), ("s3", 3000000001)],
                ["1.2345123456710000E12"],
                [("s4", 0.5), 0.1, "4.11111111111111E+15"],
            ]
        },
        number_formats=["00000-0000000-0", "yyyy-mm-dd", "00000000000", "h:mm"],
    )
    # A number that Excel wrote in the 1.23E+12 form.
    sheet = "xl/worksheets/sheet1.xml"
    xml = book.parts[sheet].decode()
    assert 't="s"' in xml
    book.parts[sheet] = xml.replace(
        "</sheetData>", '<row r="9"><c r="A9"><v>9.8765432109870000E12</v></c></row></sheetData>'
    ).encode()
    result, _ = _read(_saved(book, tmp_path, "b.xlsx"))
    for shown in (
        "1234512345671",
        "12345-1234567-1 (1234512345671)",
        "2026-12-28",
        "03000000001",
        "9876543210987",
        "12:00:00",
        "0.1",
    ):
        assert shown in result.text
    assert result.private_found and result.complete


def test_dates_in_the_1904_system(tmp_path: Path) -> None:
    book = build.excel({"s": [[("s1", 44922)]]}, number_formats=["d/m/yyyy"], date1904=True)
    result, _ = _read(_saved(book, tmp_path, "b.xlsx"))
    assert "2026-12-28" in result.text


def test_formulas_and_unused_strings_are_checked_but_not_kept(tmp_path: Path) -> None:
    book = build.excel({"s": [["shown"]]})
    sheet = "xl/worksheets/sheet1.xml"
    book.parts[sheet] = (
        book.parts[sheet]
        .decode()
        .replace("</row>", '<c r="B1" t="str"><f>"formula-words"</f><v>x</v></c></row>')
        .encode()
    )
    strings = "xl/sharedStrings.xml"
    book.parts[strings] = (
        book.parts[strings].decode().replace("</sst>", "<si><t>left-over</t></si></sst>").encode()
    )
    result, seen = _read(_saved(book, tmp_path, "b.xlsx"))
    for words in ("formula-words", "left-over"):
        assert words in seen and words not in result.text
    assert result.complete


# ----------------------------------------------------------------- Office parts
def test_a_number_typed_in_pieces_is_one_number(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.parts["word/document.xml"] = (
        f"<w:document {build.W}><w:body><w:p>"
        "<w:r><w:t>12345</w:t></w:r><w:r><w:noBreakHyphen/></w:r>"
        '<w:ins w:author="Someone"><w:r><w:t>1234567</w:t></w:r></w:ins>'
        "<w:r><w:noBreakHyphen/><w:t>1</w:t></w:r>"
        "</w:p></w:body></w:document>"
    ).encode()
    result, _ = _read(_saved(package, tmp_path))
    assert CNIC in result.text and result.private_found


def test_deleted_words_and_field_codes_are_read(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.parts["word/document.xml"] = (
        f"<w:document {build.W}><w:body><w:p>"
        "<w:del><w:r><w:delText>deleted-words</w:delText></w:r></w:del>"
        '<w:fldSimple w:instr="MERGEFIELD field-words"/>'
        "</w:p></w:body></w:document>"
    ).encode()
    result, seen = _read(_saved(package, tmp_path))
    assert "deleted-words" in result.text
    assert "field-words" in seen


def test_addresses_are_checked_but_never_kept(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.link(
        "word/document.xml", "hyperlink", "file:///C:/Users/someone/secret.txt", external=True
    )
    result, seen = _read(_saved(package, tmp_path))
    assert "Users/someone" in seen
    assert "Users/someone" not in result.text


def test_a_part_is_found_by_its_relationship_not_its_name(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.add(
        "word/odd/blob7.dat",
        f"<w:hdr {build.W}><w:p><w:r><w:t>{CNIC}</w:t></w:r></w:p></w:hdr>",
        source="word/document.xml",
        kind="header",
    )
    result, _ = _read(_saved(package, tmp_path))
    assert result.private_found and result.complete


@pytest.mark.parametrize("linked", [True, False], ids=["linked", "nothing-points-at-it"])
def test_an_unknown_part_is_reported_and_still_checked(linked: bool, tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.add(
        "word/extra.xml",
        f"<anything><deep value='x'>{CNIC}</deep></anything>",
        source="word/document.xml",
        kind="somethingNew" if linked else None,
    )
    result, _ = _read(_saved(package, tmp_path))
    assert result.private_found
    assert Reason.NO_READER in _reasons(result)
    assert not result.complete and not result.text_complete
    assert CNIC not in result.text


def test_a_stray_file_cannot_pass_as_a_list_of_links(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.add("word/hidden.rels", f"<x>{CNIC}</x>")
    result, _ = _read(_saved(package, tmp_path))
    assert result.private_found
    assert Reason.NO_READER in _reasons(result)


@pytest.mark.parametrize(
    ("name", "content_type", "kind", "reason"),
    [
        ("word/media/image1.png", "image/png", "image", Reason.PICTURE),
        (
            "word/vbaProject.bin",
            "application/vnd.ms-office.vbaProject",
            "vbaProject",
            Reason.MACROS,
        ),
        ("word/embeddings/book.bin", "application/octet-stream", "oleObject", Reason.ATTACHMENT),
    ],
)
def test_what_is_not_text_is_named_and_leaves_the_text_complete(
    name: str, content_type: str, kind: str, reason: Reason, tmp_path: Path
) -> None:
    package = _word(tmp_path)
    package.add(name, b"\x00\x01", content_type, source="word/document.xml", kind=kind)
    result, _ = _read(_saved(package, tmp_path))
    assert _reasons(result) == {reason}
    assert result.text_complete and not result.complete


def test_an_old_drawing_part_that_is_not_xml_is_still_checked(tmp_path: Path) -> None:
    package = _word(tmp_path)
    package.add(
        "word/drawing.vml",
        f"<xml><br>{CNIC}",
        source="word/document.xml",
        kind="vmlDrawing",
    )
    result, _ = _read(_saved(package, tmp_path))
    assert result.private_found and result.complete


# ----------------------------------------------------------------- hostile files
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
def test_a_document_type_is_refused_in_every_encoding(encoding: str, tmp_path: Path) -> None:
    package = _word(tmp_path)
    xml = (
        f'<?xml version="1.0" encoding="{encoding[:6]}"?>'
        '<!DOCTYPE d [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        f"<w:document {build.W}><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>"
    )
    package.parts["word/document.xml"] = xml.encode(encoding)
    result, seen = _read(_saved(package, tmp_path))
    assert Reason.DAMAGED in _reasons(result)
    assert "aaaaaaaaaa" not in seen


def test_a_password_protected_file(tmp_path: Path) -> None:
    path = tmp_path / "locked.xlsx"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504)
    assert _reasons(_read(path)[0]) == {Reason.PASSWORD}


def test_an_encrypted_zip_entry(tmp_path: Path) -> None:
    path = _saved(_word(tmp_path), tmp_path)
    data = bytearray(path.read_bytes())
    at = data.find(b"PK\x01\x02")
    data[at + 8] |= 1  # the "encrypted" flag in the list of entries
    path.write_bytes(bytes(data))
    assert _reasons(_read(path)[0]) == {Reason.PASSWORD}


@pytest.mark.parametrize(
    "limits", [Limits(parts=2), Limits(unpacked_bytes=100)], ids=["parts", "unpacked"]
)
def test_a_file_over_the_limits_is_not_opened(limits: Limits, tmp_path: Path) -> None:
    result, seen = _read(_saved(_word(tmp_path), tmp_path), limits)
    assert _reasons(result) == {Reason.TOO_LARGE}
    assert not seen


def test_one_big_part_is_skipped_and_the_rest_read(tmp_path: Path) -> None:
    package = _word(tmp_path, ["short body"], header="h" * 5000)
    result, _ = _read(_saved(package, tmp_path), Limits(part_bytes=3000))
    assert "short body" in result.text
    assert _reasons(result) == {Reason.TOO_LARGE}


def test_reading_stops_at_the_character_limit(tmp_path: Path) -> None:
    package = _word(tmp_path, ["many words here " * 100] * 50)
    result, seen = _read(_saved(package, tmp_path), Limits(chars=20_000))
    assert _reasons(result) == {Reason.CUT}
    assert not result.text_complete
    assert len(seen) < 25_000


def test_two_parts_with_one_name(tmp_path: Path) -> None:
    path = _saved(_word(tmp_path), tmp_path)
    with zipfile.ZipFile(path, "a") as out:
        out.writestr("WORD/DOCUMENT.XML", "<x/>")
    assert _reasons(_read(path)[0]) == {Reason.DAMAGED}


def test_unknown_types_and_missing_files(tmp_path: Path) -> None:
    (tmp_path / "old.doc").write_bytes(b"x")
    assert _reasons(_read(tmp_path / "old.doc")[0]) == {Reason.NO_READER}
    assert _reasons(_read(tmp_path / "gone.docx")[0]) == {Reason.DAMAGED}


# ----------------------------------------------------------------- email and web pages
def _mail(tmp_path: Path, message: EmailMessage) -> Path:
    path = tmp_path / "m.eml"
    path.write_bytes(bytes(message))
    return path


def test_the_html_copy_of_a_mail_is_checked_but_not_kept(tmp_path: Path) -> None:
    path = tmp_path / "m.eml"
    build.mail(path, subject="s", body="plain words", html=f"<p>{CNIC}</p>")
    result, _ = _read(path)
    assert result.private_found and result.complete
    assert CNIC not in result.text


def test_attached_text_and_mail_are_read(tmp_path: Path) -> None:
    inner = EmailMessage()
    inner["Subject"] = "inner-subject"
    inner.set_content("inner-words")
    message = EmailMessage()
    message["Subject"] = "outer"
    message.set_content("outer-words")
    message.add_attachment(f"number {CNIC}", filename="list.txt")
    message.add_attachment(inner)
    result, _ = _read(_mail(tmp_path, message))
    assert result.private_found and result.complete
    assert "inner-words" in result.text and CNIC not in result.text


@pytest.mark.parametrize(
    ("maintype", "subtype", "reason"),
    [
        ("image", "png", Reason.PICTURE),
        ("application", "pdf", Reason.ATTACHMENT),
        ("application", "pkcs7-mime", Reason.PASSWORD),
    ],
)
def test_attachments_that_are_not_read(
    maintype: str, subtype: str, reason: Reason, tmp_path: Path
) -> None:
    message = EmailMessage()
    message.set_content("words")
    message.add_attachment(b"x", maintype=maintype, subtype=subtype, filename="a.bin")
    assert _reasons(_read(_mail(tmp_path, message))[0]) == {reason}


@pytest.mark.parametrize(
    "raw",
    [
        b"Subject: s\nContent-Type: multipart/mixed; boundary=missing\n\nwords",
        b"Subject: s\nContent-Type: text/plain\nContent-Transfer-Encoding: base64\n\n@@@@",
        b"Subject: s\nContent-Type: text/plain; charset=utf-8\n\n\xff\xfe\xfd",
        b"",
    ],
    ids=["no-boundary", "bad-base64", "wrong-charset", "empty"],
)
def test_a_broken_mail_is_reported(raw: bytes, tmp_path: Path) -> None:
    path = tmp_path / "m.eml"
    path.write_bytes(raw)
    assert Reason.DAMAGED in _reasons(_read(path)[0])


def test_what_a_web_page_hides_is_checked_but_not_kept(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_text(
        f'<p>shown</p><!-- {CNIC} --><script>var s = "script-words";</script>'
        '<input value="box-words"><img src="data:image/png;base64,AAAA">',
        encoding="utf-8",
    )
    result, seen = _read(path)
    assert result.private_found
    assert result.text == "shown"
    assert "script-words" in seen and "box-words" in seen
    assert _reasons(result) == {Reason.PICTURE}


@pytest.mark.parametrize(
    ("data", "sound"),
    [
        ("<p>words</p>".encode("utf-16"), True),
        ('<meta charset="windows-1252"><p>words</p>'.encode("cp1252"), True),
        ('<meta charset="utf-8"><p>words \xff</p>'.encode("cp1252"), False),
        ("<p>words</p>".encode("utf-16-le"), True),
    ],
    ids=["utf-16", "cp1252", "not-the-declared-charset", "utf-16-without-mark"],
)
def test_a_web_page_in_another_encoding(data: bytes, sound: bool, tmp_path: Path) -> None:
    path = tmp_path / "p.htm"
    path.write_bytes(data)
    result, _ = _read(path)
    assert result.complete is sound


# ----------------------------------------------------------------- review fixes
def test_text_with_no_named_charset_counts_as_read_only_in_utf8(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_bytes("<p>شناختي کارڈ</p>".encode("cp1256"))
    assert _reasons(_read(path)[0]) == {Reason.DAMAGED}


@pytest.mark.parametrize(
    "markup",
    [
        '<div style="background: url(data:image/png;base64,AAAA)">words</div>',
        '<img srcset="a.png 1x, data:image/png;base64,AAAA 2x">words',
        "<iframe srcdoc=\"<img src='data:image/png;base64,AAAA'>\"></iframe>words",
        "<style>p { background: url('data:image/png;base64,AAAA') }</style>words",
    ],
    ids=["style", "srcset", "srcdoc", "css"],
)
def test_a_file_written_into_a_page_is_noticed_anywhere(markup: str, tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_text(markup, encoding="utf-8")
    result, seen = _read(path)
    assert _reasons(result) == {Reason.PICTURE}
    assert "AAAA" not in seen


def test_the_word_data_followed_by_a_colon_is_not_a_file(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_text('<p title="data: 5, 6">words</p>', encoding="utf-8")
    assert _read(path)[0].complete


def test_a_package_that_cannot_be_opened_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[bool] = []
    close = zipfile.ZipFile.close

    def watch(self: zipfile.ZipFile) -> None:
        closed.append(True)
        close(self)

    path = _saved(_word(tmp_path), tmp_path)
    monkeypatch.setattr(zipfile.ZipFile, "close", watch)
    _read(path, Limits(parts=1))
    assert closed


@pytest.mark.parametrize("what", ["string", "formula"])
def test_a_sheet_stops_while_it_is_being_read(what: str, tmp_path: Path) -> None:
    book = build.excel({"s": [["x" * 1000]]})
    sheet = "xl/worksheets/sheet1.xml"
    cell = '<c t="s"><v>0</v></c>' if what == "string" else f"<c><f>{'y' * 1000}</f></c>"
    book.parts[sheet] = (
        book.parts[sheet].decode().replace("</row>", cell * 3000 + "</row>").encode()
    )
    result, seen = _read(_saved(book, tmp_path, "b.xlsx"), Limits(chars=50_000))
    assert Reason.CUT in _reasons(result)
    assert len(seen) < 120_000  # not the three million characters the row would make


def test_words_kept_in_controls_bookmarks_and_forms_are_checked(tmp_path: Path) -> None:
    package = _word(tmp_path)
    names = ["control-name", "control-tag", "mark-name", "form-default", "list-shown", "list-value"]
    package.parts["word/document.xml"] = (
        f"<w:document {build.W}><w:body>"
        f'<w:sdt><w:sdtPr><w:alias w:val="{names[0]}"/><w:tag w:val="{names[1]}"/>'
        f'<w:dropDownList><w:listItem w:displayText="{names[4]}" w:value="{names[5]}"/>'
        "</w:dropDownList></w:sdtPr></w:sdt>"
        f'<w:p><w:bookmarkStart w:id="0" w:name="{names[2]}"/>'
        f'<w:r><w:fldChar><w:ffData><w:textInput><w:default w:val="{names[3]}"/>'
        "</w:textInput></w:ffData></w:fldChar></w:r></w:p>"
        "</w:body></w:document>"
    ).encode()
    result, seen = _read(_saved(package, tmp_path))
    for name in names:
        assert name in seen
    assert result.complete


# ----------------------------------------------------------------- plain text
def test_every_text_type_the_app_reads_has_a_reader() -> None:
    missing = [e for e in TEXT_EXTENSIONS if not supported(Path(f"file{e}"))]
    assert not missing
    assert supported(Path(".env"))


@pytest.mark.parametrize(
    ("data", "sound"),
    [
        ("words".encode("utf-16"), True),
        ("دودھ".encode(), True),
        ("شناختي کارڈ".encode("cp1256"), False),
        ("words".encode("utf-16-le"), True),
    ],
    ids=["utf-16", "utf-8", "another-encoding", "utf-16-without-mark"],
)
def test_the_encoding_of_a_text_file(data: bytes, sound: bool, tmp_path: Path) -> None:
    path = tmp_path / "t.txt"
    path.write_bytes(data)
    assert _read(path)[0].complete is sound


@pytest.mark.parametrize(
    "name", [".env", ".env.local", "prod.env", "server.pem", "private.key", "id_rsa"]
)
def test_key_files_are_checked_but_never_kept(name: str, tmp_path: Path) -> None:
    path = tmp_path / name
    path.write_text(f"token-words {CNIC}", encoding="utf-8")
    result, seen = _read(path)
    assert result.private_found and result.complete
    assert "token-words" in seen
    assert result.text == ""


def test_a_long_text_file_is_read_to_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "t.py"
    path.write_bytes("é".encode() * 100_000)  # two bytes each, cut in the middle of one
    result, seen = _read(path, Limits(chars=1_001))
    assert _reasons(result) == {Reason.CUT}
    assert len(seen.replace("\n", "")) == 1_001


# ----------------------------------------------------------------- PDF
def _pdf(tmp_path: Path, pages: list[str | None]) -> Path:
    path = tmp_path / "f.pdf"
    build.pdf(path, pages)
    return path


def _edited(tmp_path: Path, change: Callable[[PdfWriter], None], text: str = "words") -> Path:
    writer = PdfWriter()
    writer.append(PdfReader(_pdf(tmp_path, [text])))
    change(writer)
    path = tmp_path / "edited.pdf"
    writer.write(path)
    return path


def _picture(width: int, height: int) -> PageObject:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(out, "PDF")
    return PdfReader(out).pages[0]


def _found(result: ReadResult) -> set[tuple[Part, Reason]]:
    return {(skipped.part, skipped.reason) for skipped in result.skipped}


def test_a_scanned_page_among_text_pages_needs_ocr(tmp_path: Path) -> None:
    result, _ = _read(_pdf(tmp_path, ["a covering letter", None, "a last page"]))
    assert result.skipped == (Skipped(Part.PICTURE, Reason.NEEDS_OCR, 2),)
    assert "covering letter" in result.text and "last page" in result.text
    assert not result.text_complete


@pytest.mark.parametrize(
    ("size", "copies", "small"),
    [((250, 200), 1, True), ((600, 400), 1, False), ((1000, 20), 4, False)],
    ids=["logo", "card", "in-strips"],
)
def test_a_picture_on_a_text_page(
    size: tuple[int, int], copies: int, small: bool, tmp_path: Path
) -> None:
    def add(writer: PdfWriter) -> None:
        for _ in range(copies):
            writer.pages[0].merge_page(_picture(*size))

    result, _ = _read(_edited(tmp_path, add))
    assert not result.complete  # every picture is named
    assert result.text_complete is small
    assert "words" in result.text


def test_a_blank_page_is_not_missing_anything(tmp_path: Path) -> None:
    def add(writer: PdfWriter) -> None:
        writer.add_blank_page(612, 792)

    assert _read(_edited(tmp_path, add))[0].complete


def test_letters_drawn_as_shapes_need_ocr(tmp_path: Path) -> None:
    def draw(writer: PdfWriter) -> None:
        page = writer.add_blank_page(612, 792)
        shapes = DecodedStreamObject()
        shapes.set_data(b"10 10 m 100 100 l S")
        page[NameObject("/Contents")] = writer._add_object(shapes)

    assert _found(_read(_edited(tmp_path, draw))[0]) == {(Part.BODY, Reason.NEEDS_OCR)}


@pytest.mark.parametrize(
    "change",
    [
        lambda w: w.add_metadata({"/Title": CNIC}),
        lambda w: w.add_outline_item(title=CNIC, page_number=0),
        lambda w: w.add_annotation(0, FreeText(text=CNIC, rect=(50, 50, 200, 100))),
    ],
    ids=["property", "bookmark", "note"],
)
def test_what_is_beside_the_pages_is_checked_but_not_kept(
    change: Callable[[PdfWriter], object], tmp_path: Path
) -> None:
    result, _ = _read(_edited(tmp_path, change))
    assert result.private_found and result.complete
    assert CNIC not in result.text


def _add_script(writer: PdfWriter) -> None:
    action = DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject("app.alert('x')"),
        }
    )
    writer._root_object[NameObject("/OpenAction")] = action


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda w: w.add_attachment("list.txt", b"words"), Reason.ATTACHMENT),
        (_add_script, Reason.MACROS),
    ],
    ids=["attachment", "script"],
)
def test_what_a_pdf_carries_is_named(
    change: Callable[[PdfWriter], object], reason: Reason, tmp_path: Path
) -> None:
    result, _ = _read(_edited(tmp_path, change))
    assert _reasons(result) == {reason}
    assert result.text_complete


def test_a_pdf_that_keeps_an_earlier_version(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["words"])
    path.write_bytes(path.read_bytes() + b"\n%%EOF\n")
    result, _ = _read(path)
    assert _reasons(result) == {Reason.EARLIER_VERSION}
    assert result.text_complete and not result.complete


@pytest.mark.parametrize(("password", "complete"), [("", True), ("secret", False)])
def test_a_locked_pdf(password: str, complete: bool, tmp_path: Path) -> None:
    def lock(writer: PdfWriter) -> None:
        writer.encrypt(user_password=password, owner_password="owner", algorithm="AES-256")

    result, _ = _read(_edited(tmp_path, lock))
    assert result.complete is complete
    if not complete:
        assert _reasons(result) == {Reason.PASSWORD}


def test_a_pdf_with_too_many_pages(tmp_path: Path) -> None:
    result, _ = _read(_pdf(tmp_path, ["one", "two", "three"]), Limits(pages=2))
    assert _reasons(result) == {Reason.CUT}
    assert "three" not in result.text


# ----------------------------------------------------------------- the collector
def test_words_split_between_pieces_are_found() -> None:
    items = [
        Segment(Part.BODY, "x" * 7995 + CNIC[:5]),
        Segment(Part.BODY, CNIC[5:], continues=True),
    ]
    assert collect(items, lambda text: CNIC in text).private_found


def test_the_flags_count_every_skipped_part() -> None:
    items = [Skipped(Part.PICTURE, Reason.PICTURE)] * 60 + [Skipped(Part.BODY, Reason.NEEDS_OCR)]
    result = collect(items, lambda text: False)
    assert [s.reason for s in result.skipped] == [Reason.PICTURE, Reason.NEEDS_OCR]
    assert not result.complete and not result.text_complete


def test_only_the_first_characters_are_kept_and_all_are_checked() -> None:
    items = [Segment(Part.BODY, "a" * (KEEP_CHARS + 8_000)), Segment(Part.BODY, CNIC)]
    result = collect(items, lambda text: CNIC in text)
    assert result.private_found
    assert len(result.text) == KEEP_CHARS


@pytest.mark.parametrize("codes", [False, True])
def test_a_json_file_is_checked_with_its_codes_read(tmp_path: Path, codes: bool) -> None:
    written = f"\\u{ord(CNIC[0]):04x}{CNIC[1:]}" if codes else CNIC
    path = tmp_path / "data.json"
    path.write_text(f'{{"card": "{written}"}}', encoding="utf-8")

    result, _ = _read(path)

    assert result.private_found


def test_letters_written_as_two_codes_or_half_a_pair_are_read(tmp_path: Path) -> None:
    path = tmp_path / "data.json"
    path.write_text('{"a": "\\ud83d\\ude00 \\ud800 \\u00zz"}', encoding="utf-8")

    result, _ = _read(path)

    assert result.complete
