"""The reading set (phase 6H): made-up files and the words each one should yield.

Each phrase is used once, so finding it shows that that part of the file was read.
"""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from reading_set import build


@dataclass(frozen=True)
class Sample:
    id: str
    name: str
    make: Callable[[Path], None]
    expect: dict[str, str]  # part of the file -> words that must be read from it


def _text(content: str) -> Callable[[Path], None]:
    return lambda path: path.write_text(content, encoding="utf-8")


def _zip_of(names: list[str]) -> Callable[[Path], None]:
    def make(path: Path) -> None:
        with zipfile.ZipFile(path, "w") as out:
            for name in names:
                out.writestr(name, "made up")

    return make


_HTML = (
    "<html><head><title>lemon title</title></head><body><p>lime paragraph</p>"
    '<img src="x.png" alt="mango alt"><!-- papaya comment --></body></html>'
)

SAMPLES: tuple[Sample, ...] = (
    Sample("text", "notes.txt", _text("apple line"), {"body": "apple line"}),
    Sample(
        "markdown",
        "notes.md",
        _text("# fig heading\n\nguava body"),
        {"heading": "fig heading", "body": "guava body"},
    ),
    Sample(
        "long-text",
        "long.txt",
        _text("ordinary words\n" * 3000 + "kiwi at the end"),
        {"end": "kiwi at the end"},
    ),
    Sample("csv", "list.csv", _text("name,fruit\nsample,date palm"), {"row": "date palm"}),
    Sample("urdu-text", "فہرست.txt", _text("دودھ اور انڈے"), {"body": "دودھ اور انڈے"}),
    Sample(
        "html",
        "page.html",
        _text(_HTML),
        {"title": "lemon title", "body": "lime paragraph", "alt": "mango alt"},
    ),
    Sample(
        "word",
        "letter.docx",
        lambda path: build.word(
            ["peach body"],
            table=[["plum cell", "1"]],
            header="pear header",
            footer="olive footer",
            comment="melon comment",
            footnote="berry footnote",
            textbox="grape textbox",
            alt_text="cherry alt",
        ).write(path),
        {
            "body": "peach body",
            "table": "plum cell",
            "header": "pear header",
            "footer": "olive footer",
            "comment": "melon comment",
            "footnote": "berry footnote",
            "textbox": "grape textbox",
            "alt": "cherry alt",
        },
    ),
    Sample(
        "urdu-word",
        "خط.docx",
        lambda path: build.word(["قومی زبان میں خط"]).write(path),
        {"body": "قومی زبان میں خط"},
    ),
    Sample(
        "excel",
        "book.xlsx",
        lambda path: build.excel(
            {"banana sheet": [["coconut cell", 1234512345671]], "other": [["apricot hidden"]]},
            hidden=("other",),
            comment="walnut comment",
            header="almond header",
        ).write(path),
        {
            "cell": "coconut cell",
            "long-number": "1234512345671",
            "sheet-name": "banana sheet",
            "hidden-sheet": "apricot hidden",
            "comment": "walnut comment",
            "header": "almond header",
        },
    ),
    Sample(
        "slides",
        "talk.pptx",
        lambda path: build.slides(
            [["pecan title", "cashew body"]], notes="hazel notes", comment="pine comment"
        ).write(path),
        {
            "title": "pecan title",
            "body": "cashew body",
            "notes": "hazel notes",
            "comment": "pine comment",
        },
    ),
    Sample(
        "mail",
        "message.eml",
        lambda path: build.mail(
            path,
            subject="quince subject",
            body="tamarind body",
            attachment="lychee-report.pdf",
        ),
        {
            "subject": "quince subject",
            "body": "tamarind body",
            "attachment-name": "lychee-report.pdf",
        },
    ),
    Sample(
        "pdf",
        "paper.pdf",
        lambda path: build.pdf(path, ["mulberry page one", "currant page two"]),
        {"page-one": "mulberry page one", "page-two": "currant page two"},
    ),
    Sample("zip", "bundle.zip", _zip_of(["persimmon-plan.txt"]), {"name": "persimmon-plan.txt"}),
)


def _cut_in_half(make: Callable[[Path], None]) -> Callable[[Path], None]:
    def damaged(path: Path) -> None:
        make(path)
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 2])

    return damaged


def _big_word(path: Path) -> None:
    build.word(["a long ordinary paragraph " * 40] * 4000).write(path)


# Files that only have to be survived: the reader returns, and in good time.
HARD_FILES: tuple[tuple[str, str, Callable[[Path], None]], ...] = (
    ("empty-docx", "empty.docx", lambda path: path.write_bytes(b"")),
    ("cut-docx", "cut.docx", _cut_in_half(SAMPLES[6].make)),
    ("cut-pdf", "cut.pdf", _cut_in_half(SAMPLES[11].make)),
    ("not-a-zip", "garbage.xlsx", lambda path: path.write_bytes(b"not a zip file" * 100)),
    ("cut-image", "cut.png", _cut_in_half(lambda path: path.write_bytes(build.png("x")))),
    ("large-docx", "large.docx", _big_word),
)
