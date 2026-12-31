"""A made-up office and home library for trying the app's screens. See README.md."""

# Urdu full stops are meant, and a seeded generator is the point.
# ruff: noqa: RUF001, S311
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import random
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw

PROJECT = Path(__file__).resolve().parents[2]
FEWEST = 40
MOST = 5000
# Dates are counted from a fixed day, so that a seed gives the same files on any day.
TODAY = date(2026, 6, 1)

PEOPLE = ["Ayesha Testwala", "Bilal Exampleson", "Carla Sample", "Danish Mockridge"]
FIRMS = ["Blue Kite Traders", "Paper Lantern Works", "Green Step Supplies", "Quiet River Studio"]
WORKS = ["office painting", "roof repair", "printing of forms", "solar lamps", "water filters"]
URDU_WORKS = ["دفتر کی رنگائی", "چھت کی مرمت", "فارم کی چھپائی", "شمسی لیمپ", "پانی کے فلٹر"]


class Refused(Exception):
    """Nothing was written. The message says why."""


@dataclass
class Item:
    path: str
    kind: str
    language: str
    dated: date
    content: bytes
    private: bool = False
    copy_of: str | None = None
    version_of: str | None = None


# ---------------------------------------------------------------- the texts
def _sum(rng: random.Random) -> int:
    return rng.randrange(20, 4000) * 100


def _letter(rng: random.Random, when: date) -> list[str]:
    who, firm, work = rng.choice(PEOPLE), rng.choice(FIRMS), rng.choice(WORKS)
    return [
        f"{firm}",
        f"Date: {when:%d %B %Y}",
        f"Dear {who},",
        f"Thank you for asking about {work}. We can start in two weeks.",
        "Yours sincerely,",
        rng.choice(PEOPLE),
    ]


def _invoice(rng: random.Random, when: date) -> list[str]:
    amount, firm = _sum(rng), rng.choice(FIRMS)
    tax = amount * 18 // 100
    return [
        f"INVOICE {when:%Y}-{rng.randrange(100, 999)}",
        f"From: {firm}",
        f"Date: {when.isoformat()}",
        f"Work: {rng.choice(WORKS)}",
        f"Amount: {amount}",
        f"Sales tax 18%: {tax}",
        f"Total: {amount + tax}",
    ]


def _tender(rng: random.Random, when: date) -> list[str]:
    closing = when + timedelta(days=rng.randrange(14, 120))
    return [
        f"TENDER NOTICE: {rng.choice(WORKS)}",
        f"Issued on {when:%d %B %Y} by {rng.choice(FIRMS)}.",
        f"Closing date: {closing:%d %B %Y}",
        "Sealed bids with two references are invited.",
    ]


def _licence(rng: random.Random, when: date) -> list[str]:
    until = when + timedelta(days=rng.choice([90, 365, 730]))
    return [
        rng.choice(["TRADE LICENCE", "SERVICE CONTRACT", "FIRE SAFETY CERTIFICATE"]),
        f"Holder: {rng.choice(FIRMS)}",
        f"Issued on: {when:%d %B %Y}",
        f"Valid until: {until:%d %B %Y}",
    ]


def _notes(rng: random.Random, when: date) -> list[str]:
    return [
        f"Meeting notes, {when:%d %B %Y}",
        f"Present: {', '.join(rng.sample(PEOPLE, 3))}",
        f"1. {rng.choice(WORKS).capitalize()}: {rng.choice(PEOPLE)} gets two prices.",
        f"2. Next meeting in {rng.randrange(1, 5)} weeks.",
    ]


def _urdu(rng: random.Random, when: date) -> list[str]:
    return [
        "محترم جناب،",
        f"تاریخ: {when.isoformat()}",
        f"{rng.choice(URDU_WORKS)} کے بارے میں آپ کا خط ملا۔",
        f"کل رقم {_sum(rng)} روپے ہے۔",
        "شکریہ",
    ]


def _table(rng: random.Random, when: date) -> list[list[str]]:
    rows = [["Date", "Item", "Quantity", "Price"]]
    for day in range(rng.randrange(4, 12)):
        rows.append(
            [
                (when + timedelta(days=day)).isoformat(),
                rng.choice(WORKS),
                str(rng.randrange(1, 20)),
                str(_sum(rng)),
            ]
        )
    return rows


def _digits(rng: random.Random, count: int) -> str:
    """Plainly made up: it starts with zeros. Put together here, never written in the source."""
    return "0" * 4 + "".join(str(rng.randrange(10)) for _ in range(count - 4))


def _private(rng: random.Random, when: date) -> tuple[str, list[str]]:
    who = rng.choice(PEOPLE)
    return rng.choice(
        [
            (
                "bank statement",
                [
                    "BANK STATEMENT (made up)",
                    f"Name: {who}",
                    f"Account number: {_digits(rng, 14)}",
                    f"Balance on {when.isoformat()}: {_sum(rng)}",
                ],
            ),
            (
                "medical report",
                [
                    "MEDICAL REPORT (made up)",
                    f"Patient: {who}",
                    f"Date: {when:%d %B %Y}",
                    "Haemoglobin 13.1. Rest for three days.",
                ],
            ),
            (
                "salary slip",
                ["SALARY SLIP (made up)", f"Employee: {who}", f"Net pay: {_sum(rng)}"],
            ),
        ]
    )


# ---------------------------------------------------------------- the file formats
def _zip(parts: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in parts.items():
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(entry, '<?xml version="1.0" encoding="UTF-8"?>' + text)
    return out.getvalue()


_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_TYPE = "application/vnd.openxmlformats-officedocument"


def _package(main: str, content_type: str, more: str = "") -> dict[str, str]:
    return {
        "[Content_Types].xml": f'<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/{main}" ContentType="{_TYPE}.{content_type}"/>{more}</Types>',
        "_rels/.rels": f'<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_OFFICE}/officeDocument" Target="{main}"/>'
        "</Relationships>",
    }


def _docx(lines: list[str]) -> bytes:
    body = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>' for line in lines
    )
    parts = _package("word/document.xml", "wordprocessingml.document.main+xml")
    parts["word/document.xml"] = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return _zip(parts)


def _xlsx(rows: list[list[str]]) -> bytes:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    cells = "".join(
        "<row>"
        + "".join(f'<c t="inlineStr"><is><t>{escape(v)}</t></is></c>' for v in row)
        + "</row>"
        for row in rows
    )
    sheet = "xl/worksheets/sheet1.xml"
    parts = _package(
        "xl/workbook.xml",
        "spreadsheetml.sheet.main+xml",
        f'<Override PartName="/{sheet}" ContentType="{_TYPE}.spreadsheetml.worksheet+xml"/>',
    )
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{main}" xmlns:r="{_OFFICE}">'
        '<sheets><sheet name="List" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = (
        f'<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_OFFICE}/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    parts[sheet] = f'<worksheet xmlns="{main}"><sheetData>{cells}</sheetData></worksheet>'
    return _zip(parts)


def _pdf(lines: list[str]) -> bytes:
    """One page of plain Latin text."""
    text = "".join(
        "({}) Tj 0 -18 Td ".format(
            line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        )
        for line in lines
    )
    stream = f"BT /F1 12 Tf 60 770 Td {text}ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    places = []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % place for place in places)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        table,
    )
    return bytes(out)


def _photo(rng: random.Random) -> bytes:
    image = Image.new("RGB", (640, 480), tuple(rng.randrange(120, 256) for _ in range(3)))
    draw = ImageDraw.Draw(image)
    for _ in range(12):
        x, y = rng.randrange(560), rng.randrange(400)
        box = (x, y, x + rng.randrange(20, 80), y + rng.randrange(20, 80))
        colour = tuple(rng.randrange(256) for _ in range(3))
        rng.choice([draw.ellipse, draw.rectangle])(box, fill=colour)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


def _scan(lines: list[str]) -> bytes:
    """A page as a scanner would give it: a picture of the words."""
    small = Image.new("L", (420, 40 + 16 * len(lines)), 245)
    draw = ImageDraw.Draw(small)
    for row, line in enumerate(lines):
        draw.text((20, 20 + 16 * row), line, fill=20)
    out = io.BytesIO()
    small.resize((small.width * 3, small.height * 3)).save(out, "PNG")
    return out.getvalue()


def _text(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


def _csv(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8")


# ---------------------------------------------------------------- the library
_DOCUMENTS = [
    ("letter", _letter, "Letters", ["docx", "pdf", "txt"]),
    ("invoice", _invoice, "Accounts/Invoices", ["pdf", "docx"]),
    ("tender", _tender, "Tenders", ["pdf", "docx"]),
    ("licence", _licence, "Licences and contracts", ["pdf", "docx"]),
    ("meeting notes", _notes, "Meetings", ["md", "txt", "docx"]),
]
_WRITE = {"docx": _docx, "pdf": _pdf, "txt": _text, "md": _text}


def _day(rng: random.Random) -> date:
    return TODAY - timedelta(days=rng.randrange(1, 900))


def _document(rng: random.Random, number: int, language: str) -> Item:
    when = _day(rng)
    kind, words, folder, endings = rng.choice(_DOCUMENTS)
    lines = words(rng, when)
    if language != "en":
        # The simple PDF here holds Latin letters only.
        endings = [e for e in endings if e != "pdf"] or ["docx"]
        lines = _urdu(rng, when) if language == "ur" else lines + _urdu(rng, when)
    ending = rng.choice(endings)
    name = f"{kind.capitalize()} {when:%Y-%m-%d} {number:03}.{ending}"
    return Item(f"{folder}/{name}", kind, language, when, _WRITE[ending](lines))


def _specials(rng: random.Random) -> list[Item]:
    """The files that are there to be found out: copies, versions, bad names and the like."""
    made: list[Item] = []
    when = _day(rng)
    contract = _licence(rng, when)
    first = Item(
        "Licences and contracts/Cleaning contract.docx", "contract", "en", when, _docx(contract)
    )
    second = Item(
        "Licences and contracts/Cleaning contract v2.docx",
        "contract",
        "en",
        when + timedelta(days=9),
        _docx([*contract, "Added: the fee is paid each quarter."]),
        version_of=first.path,
    )
    made += [first, second]
    for number, name in enumerate(
        ["Downloads/scan0001.png", "Downloads/scan0002.png", "Scans/IMG_0007.png"]
    ):
        when = _day(rng)
        words = [_invoice, _tender, _licence][number](rng, when)
        made.append(Item(name, "scan", "en", when, _scan(words)))
    for number in range(4):
        made.append(Item(f"Photos/Photo {number + 1}.jpg", "photo", "en", _day(rng), _photo(rng)))
    for name in ["Downloads/New Document (3).txt", "Downloads/untitled.txt"]:
        when = _day(rng)
        made.append(Item(name, "letter", "en", when, _text(_letter(rng, when))))
    made.append(Item("Downloads/empty.txt", "empty", "en", _day(rng), b""))
    when = _day(rng)
    long_name = "Minutes of the meeting about " + "the repair of the back roof and " * 3
    made.append(
        Item(
            f"Meetings/{long_name.strip()}.txt",
            "meeting notes",
            "en",
            when,
            _text(_notes(rng, when)),
        )
    )
    for number in range(4):
        when = _day(rng)
        kind, lines = _private(rng, when)
        ending = "pdf" if number % 2 else "docx"
        place = "Downloads" if number == 3 else "Personal"
        made.append(
            Item(
                f"{place}/{kind.capitalize()} {number + 1}.{ending}",
                kind,
                "en",
                when,
                _WRITE[ending](lines),
                private=True,
            )
        )
    for number in range(2):
        when = _day(rng)
        rows = _table(rng, when)
        made.append(Item(f"Lists/Stock list {number + 1}.csv", "list", "en", when, _csv(rows)))
        rows = _table(rng, when)
        made.append(Item(f"Lists/Price list {number + 1}.xlsx", "list", "en", when, _xlsx(rows)))
    return made


def library(files: int, seed: int) -> list[Item]:
    """Every file of the library, in memory. The same numbers give the same files."""
    if not FEWEST <= files <= MOST:
        raise Refused(f"--files must be from {FEWEST} to {MOST}.")
    rng = random.Random(seed)
    made = _specials(rng)
    copies = max(3, files // 25)
    documents = files - len(made) - copies
    languages = ["ur"] * round(files * 0.2) + ["both"] * round(files * 0.07)
    languages += ["en"] * (documents - len(languages))
    rng.shuffle(languages)
    originals = [_document(rng, n, language) for n, language in enumerate(languages, 1)]
    made += originals
    for number, source in enumerate(rng.sample(originals, copies), 1):
        stem, ending = source.path.rsplit("/", 1)[1].rsplit(".", 1)
        made.append(
            Item(
                f"Downloads/{stem} ({number}).{ending}",
                source.kind,
                source.language,
                source.dated,
                source.content,
                copy_of=source.path,
            )
        )
    return made


def _check_place(folder: Path, listing: Path) -> None:
    if folder.is_relative_to(PROJECT):
        raise Refused("The folder is inside this project. Name one outside it.")
    if folder.exists() and not folder.is_dir():
        raise Refused("That is a file, not a folder.")
    if folder.is_dir() and any(folder.iterdir()):
        raise Refused("The folder is not empty. Nothing is removed or overwritten.")
    if listing.exists():
        raise Refused(f"{listing.name} is there already. Nothing is overwritten.")


def build(folder: Path, files: int = 150, seed: int = 1) -> Path:
    """Write the library into `folder` and its list beside it. Returns the list's path."""
    folder = Path(os.path.realpath(folder))
    listing = folder.with_name(folder.name + ".list.json")
    _check_place(folder, listing)
    items = library(files, seed)
    for item in items:
        path = folder / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(item.content)
        stamp = datetime(item.dated.year, item.dated.month, item.dated.day, 12, tzinfo=UTC)
        os.utime(path, (stamp.timestamp(), stamp.timestamp()))
    entries = [
        {
            "path": item.path,
            "kind": item.kind,
            "language": item.language,
            "date": item.dated.isoformat(),
            "copy_of": item.copy_of,
            "version_of": item.version_of,
            "private": item.private,
            "sha256": hashlib.sha256(item.content).hexdigest(),
        }
        for item in items
    ]
    with listing.open("x", encoding="utf-8") as out:
        json.dump({"seed": seed, "files": entries}, out, ensure_ascii=False, indent=1)
    return listing
