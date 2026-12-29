"""Builders for made-up Office, PDF and email files.

Everything is written by code with the standard library (and Pillow and pypdf, which the app
already has), so each test says exactly what is inside its file. Nothing here comes from a real
document.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_MAIN = "application/vnd.openxmlformats-officedocument."
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
X = (
    'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    f'xmlns:r="{_REL.rstrip("/")}"'
)
P = (
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    f'xmlns:r="{_REL.rstrip("/")}"'
)


class Package:
    """An Office file: parts, their content types and the relationships between them."""

    def __init__(self) -> None:
        self.parts: dict[str, bytes] = {}
        self.types: dict[str, str] = {}
        self.rels: dict[str, list[tuple[str, str, str, bool]]] = {}

    def link(self, source: str, kind: str, target: str, *, external: bool = False) -> str:
        links = self.rels.setdefault(source, [])
        rel_id = f"rId{len(links) + 1}"
        links.append((rel_id, kind, target, external))
        return rel_id

    def add(
        self,
        name: str,
        data: str | bytes,
        content_type: str = "application/xml",
        *,
        source: str = "",
        kind: str | None = None,
    ) -> str:
        self.parts[name] = data.encode("utf-8") if isinstance(data, str) else data
        self.types[name] = content_type
        return self.link(source, kind, name) if kind else ""

    def write(self, path: Path) -> None:
        overrides = "".join(
            f'<Override PartName="/{name}" ContentType="{kind}"/>'
            for name, kind in self.types.items()
        )
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
            out.writestr(
                "[Content_Types].xml",
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" '
                'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                f"{overrides}</Types>",
            )
            for source, links in self.rels.items():
                folder, base = posixpath.split(source)
                items = "".join(
                    f'<Relationship Id="{rel_id}" Type="{_REL}{kind}" Target='
                    + quoteattr(target if external else posixpath.relpath(target, folder or "."))
                    + (' TargetMode="External"' if external else "")
                    + "/>"
                    for rel_id, kind, target, external in links
                )
                out.writestr(
                    posixpath.join(folder, "_rels", f"{base}.rels"),
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                    f'relationships">{items}</Relationships>',
                )
            for name, data in self.parts.items():
                out.writestr(name, data)


def png(text: str = "", size: tuple[int, int] = (400, 300)) -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((20, 20), text, fill="black")
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _paragraph(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def word(
    body: list[str],
    *,
    table: list[list[str]] | None = None,
    header: str = "",
    footer: str = "",
    comment: str = "",
    footnote: str = "",
    textbox: str = "",
    alt_text: str = "",
    picture: bool = False,
) -> Package:
    package = Package()
    main = "word/document.xml"
    inner = "".join(_paragraph(text) for text in body)
    if table:
        rows = "".join(
            "<w:tr>" + "".join(f"<w:tc>{_paragraph(c)}</w:tc>" for c in row) + "</w:tr>"
            for row in table
        )
        inner += f"<w:tbl>{rows}</w:tbl>"
    if textbox:
        inner += (
            f"<w:p><w:r><w:pict><w:txbxContent>{_paragraph(textbox)}"
            "</w:txbxContent></w:pict></w:r></w:p>"
        )
    if alt_text:
        inner += (
            "<w:p><w:r><w:drawing><wp:docPr xmlns:wp="
            '"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            f'id="1" name="Picture 1" descr={quoteattr(alt_text)}/></w:drawing></w:r></w:p>'
        )
    package.add(
        main,
        f"<w:document {W}><w:body>{inner}</w:body></w:document>",
        f"{_MAIN}wordprocessingml.document.main+xml",
        kind="officeDocument",
    )
    for kind, tag, text in (("header", "hdr", header), ("footer", "ftr", footer)):
        if text:
            package.add(
                f"word/{kind}1.xml",
                f"<w:{tag} {W}>{_paragraph(text)}</w:{tag}>",
                f"{_MAIN}wordprocessingml.{kind}+xml",
                source=main,
                kind=kind,
            )
    for kind, tag, item, text in (
        ("comments", "comments", "comment", comment),
        ("footnotes", "footnotes", "footnote", footnote),
    ):
        if text:
            package.add(
                f"word/{kind}.xml",
                f'<w:{tag} {W}><w:{item} w:id="1">{_paragraph(text)}</w:{item}></w:{tag}>',
                f"{_MAIN}wordprocessingml.{kind}+xml",
                source=main,
                kind=kind,
            )
    if picture:
        package.add("word/media/image1.png", png(), "image/png", source=main, kind="image")
    return package


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def excel(
    sheets: dict[str, list[list[object]]],
    *,
    hidden: tuple[str, ...] = (),
    number_formats: list[str] | None = None,
    comment: str = "",
    header: str = "",
    date1904: bool = False,
) -> Package:
    """A workbook. A cell is text (kept as a shared string), a number, or ("s3", 46000):
    the number with style 3, where styles 1.. use `number_formats` in order."""
    package = Package()
    book = "xl/workbook.xml"
    shared: list[str] = []
    listing = ""
    for number, (name, rows) in enumerate(sheets.items(), start=1):
        cells = ""
        for r, row in enumerate(rows, start=1):
            line = ""
            for c, value in enumerate(row):
                ref = f"{_column(c)}{r}"
                if isinstance(value, str):
                    shared.append(value)
                    line += f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>'
                elif isinstance(value, tuple):
                    line += f'<c r="{ref}" s="{value[0][1:]}"><v>{value[1]}</v></c>'
                elif value is not None:
                    line += f'<c r="{ref}"><v>{value}</v></c>'
            cells += f'<row r="{r}">{line}</row>'
        extra = ""
        if header and number == 1:
            extra = f"<headerFooter><oddHeader>{escape(header)}</oddHeader></headerFooter>"
        sheet = f"xl/worksheets/sheet{number}.xml"
        rel_id = package.add(
            sheet,
            f"<worksheet {X}><sheetData>{cells}</sheetData>{extra}</worksheet>",
            f"{_MAIN}spreadsheetml.worksheet+xml",
            source=book,
            kind="worksheet",
        )
        state = ' state="hidden"' if name in hidden else ""
        listing += f'<sheet name={quoteattr(name)} sheetId="{number}"{state} r:id="{rel_id}"/>'
        if comment and number == 1:
            package.add(
                "xl/comments1.xml",
                f'<comments {X}><commentList><comment ref="A1"><text><r><t>{escape(comment)}'
                "</t></r></text></comment></commentList></comments>",
                f"{_MAIN}spreadsheetml.comments+xml",
                source=sheet,
                kind="comments",
            )
    properties = '<workbookPr date1904="1"/>' if date1904 else ""
    package.add(
        book,
        f"<workbook {X}>{properties}<sheets>{listing}</sheets></workbook>",
        f"{_MAIN}spreadsheetml.sheet.main+xml",
        kind="officeDocument",
    )
    strings = "".join(f"<si><t xml:space='preserve'>{escape(s)}</t></si>" for s in shared)
    package.add(
        "xl/sharedStrings.xml",
        f"<sst {X}>{strings}</sst>",
        f"{_MAIN}spreadsheetml.sharedStrings+xml",
        source=book,
        kind="sharedStrings",
    )
    formats = number_formats or []
    declared = "".join(
        f'<numFmt numFmtId="{164 + i}" formatCode={quoteattr(code)}/>'
        for i, code in enumerate(formats)
    )
    styles = '<xf numFmtId="0"/>' + "".join(
        f'<xf numFmtId="{164 + i}"/>' for i in range(len(formats))
    )
    package.add(
        "xl/styles.xml",
        f"<styleSheet {X}><numFmts>{declared}</numFmts><cellXfs>{styles}</cellXfs></styleSheet>",
        f"{_MAIN}spreadsheetml.styles+xml",
        source=book,
        kind="styles",
    )
    return package


def _shape(text: str) -> str:
    return f"<p:sp><p:txBody><a:p><a:r><a:t>{escape(text)}</a:t></a:r></a:p></p:txBody></p:sp>"


def slides(pages: list[list[str]], *, notes: str = "", comment: str = "") -> Package:
    package = Package()
    main = "ppt/presentation.xml"
    listing = ""
    for number, texts in enumerate(pages, start=1):
        slide = f"ppt/slides/slide{number}.xml"
        shapes = "".join(_shape(text) for text in texts)
        rel_id = package.add(
            slide,
            f"<p:sld {P}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>",
            f"{_MAIN}presentationml.slide+xml",
            source=main,
            kind="slide",
        )
        listing += f'<p:sldId id="{255 + number}" r:id="{rel_id}"/>'
        if notes and number == 1:
            package.add(
                "ppt/notesSlides/notesSlide1.xml",
                f"<p:notes {P}><p:cSld><p:spTree>{_shape(notes)}</p:spTree></p:cSld></p:notes>",
                f"{_MAIN}presentationml.notesSlide+xml",
                source=slide,
                kind="notesSlide",
            )
        if comment and number == 1:
            package.add(
                "ppt/comments/comment1.xml",
                f'<p:cmLst {P}><p:cm authorId="0"><p:text>{escape(comment)}</p:text></p:cm>'
                "</p:cmLst>",
                f"{_MAIN}presentationml.comments+xml",
                source=slide,
                kind="comments",
            )
    package.add(
        main,
        f"<p:presentation {P}><p:sldIdLst>{listing}</p:sldIdLst></p:presentation>",
        f"{_MAIN}presentationml.presentation.main+xml",
        kind="officeDocument",
    )
    return package


def _text_page(line: str) -> bytes:
    """A one-page PDF with real text (ASCII, no brackets)."""
    stream = f"BT /F1 12 Tf 40 700 Td ({line}) Tj ET".encode("ascii")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        len(objects) + 1,
        start,
    )


def pdf(path: Path, pages: list[str | None]) -> None:
    """One page per entry: its text, or None for a scanned page (a picture only)."""
    writer = PdfWriter()
    for line in pages:
        if line is None:
            scan = io.BytesIO()
            Image.open(io.BytesIO(png("scanned page", (600, 800)))).save(scan, "PDF")
            data = scan.getvalue()
        else:
            data = _text_page(line)
        writer.append(PdfReader(io.BytesIO(data)))
    writer.write(path)


def mail(
    path: Path,
    *,
    subject: str,
    body: str,
    html: str = "",
    attachment: str = "",
    sender: str = "sender@example.invalid",
) -> None:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "someone@example.invalid"
    message["Date"] = "Mon, 28 Dec 2026 10:00:00 +0500"
    message["Subject"] = subject
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")
    if attachment:
        message.add_attachment(
            b"made up", maintype="application", subtype="octet-stream", filename=attachment
        )
    path.write_bytes(bytes(message))
