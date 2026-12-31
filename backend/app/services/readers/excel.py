"""Excel files: every sheet, hidden ones too, with values as Excel shows them."""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.services.readers.items import (
    Damaged,
    Item,
    Limits,
    Part,
    Reason,
    Segment,
    Skipped,
    TooLarge,
)
from app.services.readers.package import (
    PART_ERRORS,
    Package,
    Rule,
    common_rule,
    main_part,
    read_all,
    walk_xml,
)

_BLOCK = 8_000
# Number formats that Excel knows by number alone and that show a date or a time.
_BUILTIN_DATES = frozenset([*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)])
_HEADERS = {
    name: Part.HEADER if name.endswith("Header") else Part.FOOTER
    for name in (
        f"{page}{edge}" for page in ("odd", "even", "first") for edge in ("Header", "Footer")
    )
}
_RULES_TEXT = frozenset({"formula", "formula1", "formula2"})
_SHEET_ATTRIBUTES = frozenset(
    {"display", "tooltip", "prompt", "promptTitle", "error", "errorTitle"}
)


def _is_date(number_format: int, code: str) -> bool:
    if not code:
        return number_format in _BUILTIN_DATES
    plain = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code)
    return bool(re.search(r"[ymdhs]", plain, re.IGNORECASE))


def _as_date(serial: float, date1904: bool) -> str | None:
    if not 0 <= serial < 2_958_466:
        return None
    if serial < 1:
        seconds = round(serial * 86_400)
        return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    if date1904:
        base = datetime.datetime(1904, 1, 1)
    else:
        # Excel counts a 29 February 1900 that never was.
        base = datetime.datetime(1899, 12, 30 if serial >= 60 else 31)
    moment = base + datetime.timedelta(seconds=round(serial * 86_400))
    if moment.hour or moment.minute or moment.second:
        return moment.strftime("%Y-%m-%d %H:%M")
    return moment.strftime("%Y-%m-%d")


def _masked(digits: str, code: str) -> str | None:
    """Digits laid into a format such as 00000-0000000-0, or None when it is not such a one."""
    section = code.split(";")[0]
    tokens: list[tuple[bool, str]] = []  # (is a digit place, character)
    for match in re.finditer(r'"([^"]*)"|\\(.)|(.)', section):
        quoted, escaped, bare = match.groups()
        if bare is None:
            tokens.extend((False, c) for c in (quoted if quoted is not None else escaped))
        elif bare in "0#?":
            tokens.append((True, bare))
        elif bare in "- /()+":
            tokens.append((False, bare))
        else:
            return None
    places = sum(1 for is_place, _ in tokens if is_place)
    if not places:
        return None
    digits = digits.zfill(sum(1 for is_place, c in tokens if is_place and c == "0"))
    # One entry for each place, filled from the right; extra digits go into the first.
    if len(digits) < places:
        filled = [""] * (places - len(digits)) + list(digits)
    else:
        spare = len(digits) - places
        filled = [digits[: spare + 1], *digits[spare + 1 :]]
    out: list[str] = []
    for is_place, character in tokens:
        out.append(filled.pop(0) if is_place else character)
    return "".join(out).strip()


def show_number(value: str, number_format: int, code: str, date1904: bool) -> str:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    if _is_date(number_format, code):
        return _as_date(float(number), date1904) or value
    # Excel keeps 15 digits, and writes long numbers in the 1.23E+12 form.
    plain = format(Decimal(format(float(number), ".15g")), "f")
    if code and plain.isdigit():
        shown = _masked(plain, code)
        if shown is not None and shown != plain:
            # Both, so that the digits are found however they are looked for.
            return f"{shown} ({plain})"
    return plain


class _Full(Exception):
    """A sheet holds more text than is read from one file."""


@dataclass
class _Book:
    sheets: dict[str, str] = field(default_factory=dict)  # part name -> sheet name
    numbers: dict[str, int] = field(default_factory=dict)
    defined_names: list[str] = field(default_factory=list)
    date1904: bool = False
    strings: list[str] = field(default_factory=list)
    used: set[int] = field(default_factory=set)
    formats: list[tuple[int, str]] = field(default_factory=list)  # by cell style


def _read_workbook(package: Package, main: str, book: _Book) -> None:
    targets = {link.rel_id: link.target for link in package.links.get(main, [])}
    inside = False

    def start(element: str, attributes: dict[str, str]) -> None:
        nonlocal inside
        if element == "sheet":
            for value in attributes.values():
                if value in targets:
                    target = targets[value]
                    book.sheets[target] = attributes.get("name", "")
                    book.numbers[target] = len(book.numbers) + 1
        elif element == "workbookPr":
            book.date1904 = attributes.get("date1904") in ("1", "true")
        elif element == "definedName":
            inside = True
            book.defined_names.append(attributes.get("name", "") + " ")

    def end(element: str) -> None:
        nonlocal inside
        if element == "definedName":
            inside = False

    def text(data: str) -> None:
        if inside:
            book.defined_names[-1] += data

    with package.open(main) as stream:
        for _ in walk_xml(stream, start, end, text):
            pass


def _read_strings(package: Package, name: str, book: _Book) -> list[str]:
    """Fill the shared strings and return the pronunciation notes kept beside them."""
    current: list[str] = []
    notes: list[str] = []
    in_text = phonetic = False

    def start(element: str, _attributes: dict[str, str]) -> None:
        nonlocal in_text, phonetic
        if element == "t":
            in_text = True
        elif element == "rPh":
            phonetic = True

    def end(element: str) -> None:
        nonlocal in_text, phonetic
        if element == "t":
            in_text = False
        elif element == "rPh":
            phonetic = False
        elif element == "si":
            book.strings.append("".join(current))
            current.clear()

    def text(data: str) -> None:
        if in_text:
            (notes if phonetic else current).append(data)

    with package.open(name) as stream:
        for _ in walk_xml(stream, start, end, text):
            pass
    return notes


def _read_styles(package: Package, name: str, book: _Book) -> None:
    codes: dict[int, str] = {}
    styles: list[int] = []
    in_cell_styles = False

    def start(element: str, attributes: dict[str, str]) -> None:
        nonlocal in_cell_styles
        if element == "numFmt":
            codes[int(attributes.get("numFmtId", "0"))] = attributes.get("formatCode", "")
        elif element == "cellXfs":
            in_cell_styles = True
        elif element == "xf" and in_cell_styles:
            styles.append(int(attributes.get("numFmtId", "0")))

    def end(element: str) -> None:
        nonlocal in_cell_styles
        if element == "cellXfs":
            in_cell_styles = False

    with package.open(name) as stream:
        for _ in walk_xml(stream, start, end, lambda data: None):
            pass
    book.formats = [(style, codes.get(style, "")) for style in styles]


def _read_sheet(package: Package, name: str, book: _Book) -> Iterator[Item]:
    number = book.numbers.get(name)
    body: list[str] = []
    size = 0
    row: list[str] = []
    cell_type = "n"
    style = 0
    value: list[str] = []
    formula: list[str] = []
    capture: list[str] | None = None
    other: dict[Part, list[str]] = {Part.HEADER: [], Part.FOOTER: [], Part.METADATA: []}
    started = False
    held = 0

    def hold(length: int) -> None:
        # One long string can be shown in very many cells, so this is counted as it grows.
        nonlocal held
        held += length
        if held > package.limits.chars:
            raise _Full

    def start(element: str, attributes: dict[str, str]) -> None:
        nonlocal cell_type, style, capture
        for key in _SHEET_ATTRIBUTES.intersection(attributes):
            hold(len(attributes[key]))
            other[Part.METADATA].append(attributes[key])
        if element == "c":
            cell_type = attributes.get("t", "n")
            style = int(attributes.get("s", "0") or 0)
            value.clear()
            formula.clear()
        elif element == "v" or (element == "t" and cell_type == "inlineStr"):
            capture = value
        elif element == "f":
            capture = formula
        elif element in _HEADERS:
            capture = other[_HEADERS[element]]
        elif element in _RULES_TEXT:
            capture = other[Part.METADATA]

    def end(element: str) -> None:
        nonlocal capture, size
        if element in ("v", "t", "f") or element in _HEADERS or element in _RULES_TEXT:
            capture = None
        elif element == "c":
            raw = "".join(value)
            if cell_type == "s" and raw:
                index = int(raw)
                if not 0 <= index < len(book.strings):
                    raise Damaged("a cell points at no string")
                book.used.add(index)
                shown = book.strings[index]
            elif cell_type == "b":
                shown = "TRUE" if raw == "1" else "FALSE"
            elif cell_type == "n" and raw:
                number_format, code = (
                    book.formats[style] if 0 <= style < len(book.formats) else (0, "")
                )
                shown = show_number(raw, number_format, code, book.date1904)
            else:
                shown = raw
            if shown:
                hold(len(shown))
                row.append(shown)
                size += len(shown)
            if formula:
                written = "=" + "".join(formula)
                hold(len(written))
                other[Part.METADATA].append(written)
            value.clear()
            formula.clear()
        elif element == "row" and row:
            body.append(" | ".join(row) + "\n")
            row.clear()

    def text(data: str) -> None:
        if capture is not None:
            if capture is not value and capture is not formula:
                hold(len(data))  # cells and formulas are counted when the cell ends
            capture.append(data)

    def block() -> Iterator[Item]:
        nonlocal size, started
        joined = "".join(body)
        body.clear()
        size = 0
        if joined.strip():
            yield Segment(Part.SHEET, joined, number, continues=started)
            started = True

    if book.sheets.get(name):
        yield Segment(Part.SHEET, book.sheets[name], number)
    try:
        with package.open(name) as stream:
            for _ in walk_xml(stream, start, end, text):
                if size >= _BLOCK:
                    yield from block()
    except _Full:
        yield Skipped(Part.SHEET, Reason.CUT, number)
    except TooLarge:
        yield Skipped(Part.SHEET, Reason.TOO_LARGE, number)
    except PART_ERRORS:
        yield Skipped(Part.SHEET, Reason.DAMAGED, number)
    if row:
        body.append(" | ".join(row) + "\n")
    yield from block()
    for part, words in other.items():
        if words:
            yield Segment(part, "\n".join(words), number, keep=part is not Part.METADATA)


def read(path: Path, limits: Limits) -> Iterator[Item]:
    with Package(path, limits) as package:
        main = main_part(package, "workbook", "sheets")
        book = _Book()
        _read_workbook(package, main, book)
        kinds = package.kinds()
        notes: list[str] = []
        for name, kind in kinds.items():
            if name not in package.entries:
                continue
            if kind == "sharedStrings":
                notes.extend(_read_strings(package, name, book))
            elif kind == "styles":
                _read_styles(package, name, book)

        def rule_for(name: str, kind: str, content_type: str) -> Rule:
            if name == main:
                return Rule("workbook", Part.SHEET)
            if kind in ("worksheet", "dialogsheet"):
                return Rule("sheet", Part.SHEET)
            if kind == "sharedStrings":
                return Rule("strings")
            if kind == "comments":
                return Rule("text", Part.COMMENT, frozenset({"t"}), keep=True)
            if kind == "threadedComment":
                return Rule("text", Part.COMMENT, frozenset({"text"}), keep=True)
            return common_rule(name, kind, content_type)

        def workbook(_name: str, _number: int | None) -> Iterator[Item]:
            if book.defined_names:
                yield Segment(Part.METADATA, "\n".join(book.defined_names), keep=False)

        def sheet(name: str, _number: int | None) -> Iterator[Item]:
            yield from _read_sheet(package, name, book)

        def strings(_name: str, _number: int | None) -> Iterator[Item]:
            # Strings no cell shows (left by a deleted cell) are still in the file.
            unused = [s for i, s in enumerate(book.strings) if i not in book.used]
            if unused or notes:
                yield Segment(Part.METADATA, "\n".join([*unused, *notes]), keep=False)

        yield from read_all(
            package,
            rule_for,
            book.numbers,
            special={"workbook": workbook, "sheet": sheet, "strings": strings},
        )
