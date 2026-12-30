# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""An upload sends the whole file, so only a file that was read in full goes without asking."""

from __future__ import annotations

import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from read_state import mark_read
from sqlalchemy import func, select
from test_cloud_outbound import (  # noqa: F401
    _file,
    _record,
    client,
    database,
    needs_db,
)
from test_cloud_upload_safety import FakeCloud, cloud  # noqa: F401

from app.db.models import Asset, AssetChunk
from app.db.models_cloud import CloudSyncState
from app.db.session import AsyncSessionLocal
from app.modules.cloud_storage import routes_cloud
from app.services import extractors
from app.services.extractors import MAX_STORED_CHUNKS, extract_content_cpu, unread_parts
from app.workers.arq_worker import store_text
from app.workers.gpu_service import TRANSCRIPT_CUT


def reason(path: Path, source: str | None, *, text: str = "Some words.", pieces: int = 1) -> Any:
    """What the stored facts say, then what a look into the file says."""
    asset = Asset(
        full_path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        size_bytes=path.stat().st_size,
        text_source=source,
    )
    return routes_cloud._not_read_in_full(asset, pieces, text) or unread_parts(path)


def plain(folder: Path, name: str, content: str = "Some words.") -> Path:
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path


def pdf(path: Path, *pages: str, form: str | None = None, fast_web: bool = False) -> Path:
    """A small PDF with one line of typed text per page ("" = an empty page)."""
    count = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
    field = 4 + 2 * count
    acroform = f" /AcroForm << /Fields [{field} 0 R] >>" if form else ""
    objects = [
        f"<< /Type /Catalog /Pages 2 0 R{acroform} >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, line in enumerate(pages):
        stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET" if line else ""
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    if form:
        objects.append(f"<< /FT /Tx /T (holder) /V ({form}) >>")
    body, offsets = b"%PDF-1.4\n", []
    if fast_web:  # the header of a file laid out for fast web view, with its first end mark
        number = len(objects) + 1
        first = f"{number} 0 obj\n<< /Linearized 1 /L 0000000000 >>\nendobj\n%%EOF\n"
        objects.append("null")
        body += first.encode()
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n".encode()
    table = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    table += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    table += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    whole = body + table.encode()
    path.write_bytes(whole.replace(b"/L 0000000000", f"/L {len(whole):010d}".encode()))
    return path


def scan(path: Path, pages: int) -> Path:
    """A PDF of photographed pages: one picture each, no typed text."""
    images = [Image.new("RGB", (60, 80), "white") for _ in range(pages)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path


def docx(path: Path, *, header: str = "", footer: str = "", picture: bool = False) -> Path:
    import docx as python_docx

    document = python_docx.Document()
    document.add_paragraph("Meeting notes about the garden.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Roses", "Twelve"
    if header:
        document.sections[0].header.paragraphs[0].text = header
    if footer:
        document.sections[0].footer.paragraphs[0].text = footer
    if picture:
        image = path.with_suffix(".png")
        Image.new("RGB", (10, 10)).save(image)
        document.add_picture(str(image))
    document.save(str(path.with_suffix(".tmp")))
    # The library's template carries a preview picture of its own; drop it.
    with zipfile.ZipFile(path.with_suffix(".tmp")) as made, zipfile.ZipFile(path, "w") as out:
        for name in made.namelist():
            if name.startswith("docProps/thumbnail"):
                continue
            content = made.read(name)
            if name == "_rels/.rels":
                content = re.sub(rb"<Relationship [^>]*thumbnail[^>]*/>", b"", content)
            out.writestr(name, content)
    return path


_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def rewritten(source: Path, path: Path, *, part: str, content: str) -> Path:
    """A copy of a Word file with one part added, or replaced."""
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            if name != part:
                new.writestr(name, old.read(name))
        new.writestr(part, content)
    return path


def body(source: Path, path: Path, extra: str) -> Path:
    with zipfile.ZipFile(source) as archive:
        document = archive.read("word/document.xml").decode()
    return rewritten(
        source,
        path,
        part="word/document.xml",
        content=document.replace("<w:body>", f"<w:body>{extra}"),
    )


# ------------------------------------------------------------------ what counts as read
@pytest.mark.parametrize("name", ["sheet.xlsx", "slides.pptx", "bundle.zip", "setup.exe", ".env"])
def test_a_kind_the_app_cannot_read_is_never_counted_as_read(tmp_path: Path, name: str) -> None:
    assert reason(plain(tmp_path, name), "file") == "the app cannot read this kind of file"


def test_a_short_text_file_read_from_the_file_is_read(tmp_path: Path) -> None:
    assert reason(plain(tmp_path, "prices.txt"), "file") is None


@pytest.mark.parametrize(
    ("content", "source", "text", "pieces", "why"),
    [
        ("x" * 40_000, "file", "x", 1, "longer than the part that is read"),
        ("x", "file", "x", MAX_STORED_CHUNKS, "longer than the part that is kept"),
        ("x", None, "x", 1, "not recorded"),
        ("x", "cloud_only", "x", 1, "not recorded"),
        ("x", "file", "", 0, "no text was read"),
        ("x", "file", "P\x00a\x00s\x00", 1, "could not be decoded"),
        ("x", "file", "caf\ufffd", 1, "could not be decoded"),
    ],
)
def test_a_text_file_that_may_hold_more_than_was_checked(
    tmp_path: Path, content: str, source: str | None, text: str, pieces: int, why: str
) -> None:
    path = plain(tmp_path, "notes.txt", content)
    assert why in reason(path, source, text=text, pieces=pieces)


def test_sound_needs_a_full_transcript_and_video_is_never_read(tmp_path: Path) -> None:
    sound = plain(tmp_path, "memo.mp3")
    assert reason(sound, "whisper") is None
    assert "not finished" in reason(sound, "waiting_transcript")
    cut = f"Hello.\n{TRANSCRIPT_CUT}10 minutes.]"
    assert reason(sound, "whisper", text=cut) == "only its start was transcribed"
    assert "video" in reason(plain(tmp_path, "clip.mp4"), "whisper")


def test_typed_pdf_pages_are_read_unless_something_on_them_is_skipped(tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import FreeText

    good = pdf(tmp_path / "good.pdf", "Invoice for paint", "Second page")
    assert reason(good, "file") is None

    gap = pdf(tmp_path / "gap.pdf", "One", "Two", "")
    assert reason(gap, "file") == "page 3 has no readable text"
    assert "form" in reason(pdf(tmp_path / "form.pdf", "Fill in", form="secret"), "file")

    writer = PdfWriter(clone_from=str(good))
    writer.add_annotation(0, FreeText(text="private remark", rect=(10, 10, 200, 40)))
    writer.write(str(tmp_path / "noted.pdf"))
    assert reason(tmp_path / "noted.pdf", "file") == "the notes on page 1 were not read"

    writer = PdfWriter(clone_from=str(good))
    writer.add_attachment("inside.txt", b"private")
    writer.write(str(tmp_path / "attached.pdf"))
    assert "attached" in reason(tmp_path / "attached.pdf", "file")

    # A photographed page behind a typed one: the reader never looks at it.
    writer = PdfWriter(clone_from=str(good))
    writer.append(PdfReader(str(scan(tmp_path / "photo.pdf", 1))))
    writer.write(str(tmp_path / "mixed.pdf"))
    assert reason(tmp_path / "mixed.pdf", "file") == "a picture on page 3 was not read"

    writer = PdfWriter(clone_from=str(good))
    writer.encrypt("open sesame", algorithm="RC4-128")
    writer.write(str(tmp_path / "locked.pdf"))
    assert reason(tmp_path / "locked.pdf", "file") == "it is locked with a password"

    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    assert "could not be opened" in reason(tmp_path / "broken.pdf", "file")
    assert "not finished" in reason(scan(tmp_path / "scan.pdf", 1), "tesseract")


def test_a_pdf_that_keeps_an_earlier_version_is_not_sent(tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter

    earlier = "it may still hold an earlier version"
    good = pdf(tmp_path / "good.pdf", "Invoice for paint")
    web = pdf(tmp_path / "web.pdf", "Invoice for paint", fast_web=True)
    assert web.read_bytes().count(b"%%EOF") == 2
    assert len(PdfReader(str(web)).pages) == 1
    assert reason(good, "file") is None and reason(web, "file") is None

    for source in (good, web):
        changed = tmp_path / f"changed-{source.name}"
        writer = PdfWriter(str(source), incremental=True)
        writer.add_metadata({"/Title": "Second try"})
        writer.write(str(changed))
        assert changed.read_bytes().startswith(source.read_bytes())
        assert reason(changed, "file") == earlier

    tail = tmp_path / "tail.pdf"
    tail.write_bytes(good.read_bytes() + b"\nleft behind")
    assert reason(tail, "file") == earlier


def test_words_beside_the_text_are_checked_too(tmp_path: Path) -> None:
    import docx as python_docx
    from PIL import PngImagePlugin
    from pypdf import PdfWriter

    secret = "Passport number X1234567"
    good = pdf(tmp_path / "good.pdf", "Invoice for paint")
    assert routes_cloud._look_into(str(good)) is None
    private = "its properties, links or hidden fields look private"

    writer = PdfWriter(clone_from=str(good))
    writer.add_metadata({"/Subject": secret})
    writer.write(str(tmp_path / "subject.pdf"))
    writer = PdfWriter(clone_from=str(good))
    outer = writer.add_outline_item(title="Contents", page_number=0)
    writer.add_outline_item(title=secret, page_number=0, parent=outer)
    writer.write(str(tmp_path / "bookmark.pdf"))

    plain_word = docx(tmp_path / "plain.docx")
    assert routes_cloud._look_into(str(plain_word)) is None
    document = python_docx.Document(str(plain_word))
    document.core_properties.keywords = secret
    document.save(str(tmp_path / "keywords.docx"))

    picture = Image.new("RGB", (10, 10))
    picture.save(tmp_path / "plain.jpg")
    assert routes_cloud._look_into(str(tmp_path / "plain.jpg")) is None
    exif = Image.Exif()
    exif[0x010E] = secret  # the description
    picture.save(tmp_path / "described.jpg", exif=exif)
    exif = Image.Exif()
    exif[0x9C9C] = secret.encode("utf-16-le")  # the comment Windows writes
    picture.save(tmp_path / "commented.jpg", exif=exif)
    note = PngImagePlugin.PngInfo()
    note.add_text("Comment", secret, zip=True)
    picture.save(tmp_path / "noted.png", pnginfo=note)

    for name in (
        "subject.pdf",
        "bookmark.pdf",
        "keywords.docx",
        "described.jpg",
        "commented.jpg",
        "noted.png",
    ):
        assert routes_cloud._look_into(str(tmp_path / name)) == private, name


def test_a_file_too_large_or_slow_to_check_counts_as_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = pdf(tmp_path / "good.pdf", "One", "Two")
    monkeypatch.setattr(extractors, "CHECK_SECONDS", -1.0)
    assert reason(good, "file") == "checking it took too long"
    monkeypatch.setattr(extractors, "MAX_CHECK_PAGES", 1)
    assert reason(good, "file") == "it has too many pages to check"
    monkeypatch.setattr(extractors, "MAX_CHECK_BYTES", 10)
    assert reason(good, "file") == "it is too large to check"


def test_a_picture_goes_with_its_text_unless_it_holds_more_or_the_text_was_cut(
    tmp_path: Path,
) -> None:
    one, two = tmp_path / "one.png", tmp_path / "two.tiff"
    Image.new("RGB", (10, 10)).save(one)
    Image.new("RGB", (10, 10)).save(two, save_all=True, append_images=[Image.new("RGB", (10, 10))])

    assert reason(one, "tesseract") is None
    assert "kept" in reason(one, "docling", pieces=MAX_STORED_CHUNKS)
    assert "not finished" in reason(one, "waiting_ocr")
    assert reason(two, "tesseract") == "only the first picture in it was read"


def test_a_word_file_is_read_only_when_it_is_body_text_and_tables(tmp_path: Path) -> None:
    text = "Meeting notes about the garden.\nRoses | Twelve"
    good = docx(tmp_path / "good.docx")
    assert reason(good, "file", text=text) is None

    def why(path: Path) -> str:
        return reason(path, "file", text=text)

    assert why(docx(tmp_path / "h.docx", header="Account 123")) == "the header was not read"
    assert why(docx(tmp_path / "f.docx", footer="Account 123")) == "the footer was not read"
    assert "picture" in why(docx(tmp_path / "p.docx", picture=True))

    note = (
        f"<w:comments {_NS}><w:comment><w:p><w:r><w:t>x</w:t></w:r></w:p></w:comment></w:comments>"
    )
    added = rewritten(good, tmp_path / "c.docx", part="word/comments.xml", content=note)
    assert why(added) == "the comments were not read"
    foot = note.replace("comments", "footnotes").replace("w:comment>", "w:footnote>")
    added = rewritten(good, tmp_path / "n.docx", part="word/footnotes.xml", content=foot)
    assert why(added) == "the footnotes were not read"
    box = "<w:p><w:r><w:pict><w:txbxContent><w:p/></w:txbxContent></w:pict></w:r></w:p>"
    assert why(body(good, tmp_path / "t.docx", box)) == "a text box was not read"
    held = "<w:p><w:r><w:object/></w:r></w:p>"
    assert why(body(good, tmp_path / "o.docx", held)) == "an embedded object was not read"
    gone = "<w:p><w:del><w:r><w:delText>old account</w:delText></w:r></w:del></w:p>"
    assert why(body(good, tmp_path / "d.docx", gone)) == "its tracked changes were not read"
    hidden = "<w:sdt><w:sdtContent><w:p><w:r><w:t>more</w:t></w:r></w:p></w:sdtContent></w:sdt>"
    assert why(body(good, tmp_path / "s.docx", hidden)) == "part of its text was not read"
    other = rewritten(good, tmp_path / "x.docx", part="word/afchunk.mht", content="private")
    assert why(other) == "it holds parts that were not read"
    preview = rewritten(good, tmp_path / "v.docx", part="docProps/thumbnail.jpeg", content="x")
    assert "picture" in why(preview)


# ------------------------------------------------------------------ the upload itself
async def _stored(asset_id: uuid.UUID, text: str) -> None:
    """As if the file had been read from its own text, with this size now."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        asset.extracted_text_preview, asset.text_source = text, "file"
        asset.size_bytes = Path(asset.full_path).stat().st_size
        asset.sha256 = None  # the file was written since its row was made
        mark_read(asset)
        await db.commit()


async def _read(asset_id: uuid.UUID) -> int:
    """Read the file as the worker does; returns how many pieces were kept."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        extraction = extract_content_cpu(asset.full_path, asset_id=str(asset.id))
        asset.text_source = "file"
        await store_text(db, asset, extraction.text, extraction.chunks)
        await db.commit()
        return await db.scalar(
            select(func.count()).select_from(AssetChunk).where(AssetChunk.asset_id == asset_id)
        )


@needs_db
async def test_upload_sends_only_what_was_read_in_full(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def fake_upload(local_path: Path, **wanted: Any) -> dict[str, Any]:
        sent.append(local_path.name)
        return {
            "remote_md5": "a" * 32,
            "remote_sha256": "b" * 64,
            "remote_size_bytes": 1,
            "verified": True,
            "remote_path": wanted["remote_rel_path"],
            "local_md5": "a" * 32,
            "local_sha256": wanted["expected_sha256"],
        }

    monkeypatch.setattr(routes_cloud, "upload_and_verify_via_rclone", fake_upload)
    monkeypatch.setattr(routes_cloud, "cloud_files_named", lambda *_: [])
    folder = tmp_path / "docs"

    async def upload(asset: Asset) -> httpx.Response:
        record = await _record(asset, CloudSyncState.NEEDS_UPLOAD)
        return await client.post(f"/api/cloud/upload/{record}")

    for name in ("sheet.xlsx", "slides.pptx", "bundle.zip"):
        refused = await upload(await _file(folder, name, "Numbers for the garden shed."))
        assert refused.status_code == 403, name
        assert "cannot read this kind of file" in refused.json()["detail"]

    words = "The garden needs water in the evening.\n" * 2000
    long = await _file(folder, "long.txt", words + "Passport number X1234567.")
    await _read(long.id)
    refused = await upload(long)
    assert refused.status_code == 403 and "longer than" in refused.json()["detail"]

    headings = "".join(f"# Part {i}\nShort.\n" for i in range(40))
    many = await _file(folder, "many.md", headings)
    assert await _read(many.id) == MAX_STORED_CHUNKS
    refused = await upload(many)
    assert refused.status_code == 403 and "longer than" in refused.json()["detail"]
    assert sent == []

    short = await _file(folder, "prices.txt", "Paint and brushes for the shed. " * 20)
    await _read(short.id)
    assert (await upload(short)).status_code == 200
    assert sent == ["prices.txt"]

    typed = await _file(folder, "typed.pdf", "")
    pdf(Path(typed.full_path), "Paint and brushes for the shed. " * 4, "")
    await _stored(typed.id, "Paint and brushes for the shed. " * 4)
    refused = await upload(typed)
    assert refused.status_code == 403
    assert "page 2 has no readable text" in refused.json()["detail"]
    assert sent == ["prices.txt"]


@needs_db
async def test_a_file_changed_after_it_was_looked_into_is_not_sent(
    client: httpx.AsyncClient,
    tmp_path: Path,
    cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset = await _file(tmp_path / "docs", "prices.txt", "Paint and brushes. " * 20)
    record = await _record(asset, CloudSyncState.NEEDS_UPLOAD)

    def swapped(path: str) -> None:
        Path(path).write_text("Passport number X1234567.", encoding="utf-8")

    monkeypatch.setattr(routes_cloud, "unread_parts", swapped)

    refused = await client.post(f"/api/cloud/upload/{record}")

    assert refused.status_code == 409, refused.text
    assert cloud.uploads == []


def rewrite(source: Path, target: Path, part: str, old: str, new: str) -> Path:
    """The same Word file with one of its parts changed."""
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    assert old.encode() in parts[part], (part, old)
    parts[part] = parts[part].replace(old.encode(), new.encode(), 1)
    with zipfile.ZipFile(target, "w") as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return target


def test_link_addresses_and_hidden_fields_of_a_word_file_are_checked(tmp_path: Path) -> None:
    good = docx(tmp_path / "good.docx")
    private = "its properties, links or hidden fields look private"
    run = "<w:r><w:instrText>{}</w:instrText></w:r>"
    link = (
        '<Relationship Id="rId99" TargetMode="External" Target="{}" Type="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships/hyperlink"/></Relationships>'
    )
    body = "word/document.xml"
    cases = {
        "link": ("word/_rels/document.xml.rels", "</Relationships>", link),
        "field": (body, "</w:p>", run.format('HYPERLINK "pass') + run.format('port"') + "</w:p>"),
        "simple": (body, "</w:p>", '<w:fldSimple w:instr="DOCVARIABLE cnic"/></w:p>'),
        "bookmark": (body, "</w:p>", '<w:bookmarkStart w:id="9" w:name="Passport_copy"/></w:p>'),
        "variable": (
            "word/settings.xml",
            "</w:settings>",
            '<w:docVars><w:docVar w:name="who" w:val="NADRA form"/></w:docVars></w:settings>',
        ),
        "control": (
            body,
            "</w:p>",
            '<w:sdt><w:sdtPr><w:alias w:val="IBAN"/></w:sdtPr></w:sdt></w:p>',
        ),
    }
    for name, (part, old, new) in cases.items():
        fine = new.format("https://example.com/a") if name == "link" else new
        secret = new.format("https://example.com/my%20passport") if name == "link" else new
        made = rewrite(good, tmp_path / f"{name}.docx", part, old, secret)
        assert routes_cloud._look_into(str(made)) == private, name
        if name == "link":
            made = rewrite(good, tmp_path / "fine-link.docx", part, old, fine)
            assert routes_cloud._look_into(str(made)) is None


def test_link_addresses_of_a_pdf_are_checked_and_one_with_a_script_is_not_sent(
    tmp_path: Path,
) -> None:
    from pypdf import PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    good = pdf(tmp_path / "good.pdf", "Invoice for paint")

    def linked(name: str, url: str) -> Path:
        writer = PdfWriter(clone_from=str(good))
        writer.add_annotation(page_number=0, annotation=Link(rect=(0, 0, 9, 9), url=url))
        writer.write(str(tmp_path / name))
        return tmp_path / name

    assert routes_cloud._look_into(str(linked("plain.pdf", "https://example.com/paint"))) is None
    private = linked("private.pdf", "https://example.com/my%20passport")
    assert routes_cloud._look_into(str(private)) == (
        "its properties, links or hidden fields look private"
    )

    action = DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject("app.alert('hello');"),
        }
    )
    writer = PdfWriter(clone_from=str(good))
    writer.root_object[NameObject("/OpenAction")] = action
    writer.write(str(tmp_path / "script.pdf"))
    assert unread_parts(tmp_path / "script.pdf") == "it holds a script"


def test_web_pages_and_text_with_a_picture_in_it_are_not_sent(tmp_path: Path) -> None:
    web = "the app cannot read web pages in full yet"
    for name in ("page.html", "PAGE.HTM"):
        assert reason(plain(tmp_path, name, "<p>pass<b></b>port</p>"), "file") == web
    note = plain(tmp_path, "note.md", "![x](data:image/png;base64,AAAA)")
    text = note.read_text(encoding="utf-8")
    assert reason(note, "file", text=text) == "a picture written into it was not read"
