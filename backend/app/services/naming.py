"""What a file would be called: the answer to a project's folder and name templates.

`wanted_name` is plain code. It looks at what it is given and touches no disk, no database and
no network, so any feature can ask it. Its answer is only a suggestion: a rename is a move, so
it becomes a proposal and waits for the owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from app.services.dates import ORDINAL, URDU_MONTHS, parse_date_string
from app.services.executor import fit_name
from app.services.privacy import detect_sensitivity

TOKENS = ("year", "month", "date", "type", "project", "name")
EARLIEST = date(1950, 1, 1)
NO_TYPE = "Document"

# ------------------------------------------------------------------------- the kind of document
DOC_TYPE_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("PASSPORT", ("passport",)),
    ("NATIONAL_ID", ("cnic", "nadra", "national id", "nicop", "identity card", "id card")),
    ("VISA", ("visa",)),
    ("DRIVERS_LICENSE", ("driving license", "driver's license", "drivers license")),
    ("INSURANCE", ("insurance", "policy", "health plan", "coverage")),
    ("WARRANTY", ("warranty", "applecare", "guarantee")),
    ("LEASE", ("lease", "tenancy", "rental agreement")),
    ("CONTRACT", ("contract", "agreement")),
    ("SUBSCRIPTION", ("subscription", "membership")),
    ("DOMAIN_LICENSE", ("domain", "ssl", "certificate", "license key")),
    ("PERMIT", ("permit", "registration", "licence", "license")),
]
# Documents treated as private even when the text holds no other sensitive word.
ALWAYS_PRIVATE_TYPES = frozenset({"PASSPORT", "NATIONAL_ID", "VISA"})

_TYPE_WORDS = {
    "PASSPORT": "Passport",
    "NATIONAL_ID": "National ID",
    "VISA": "Visa",
    "DRIVERS_LICENSE": "Driving licence",
    "INSURANCE": "Insurance",
    "WARRANTY": "Warranty",
    "LEASE": "Lease",
    "CONTRACT": "Contract",
    "SUBSCRIPTION": "Subscription",
    "DOMAIN_LICENSE": "Certificate",
    "PERMIT": "Permit",
}
# In a file's name a word must stand alone: "visa" is not in "advisable".
_PAPER_TYPES = (("Invoice", "invoice"), ("Receipt", "receipt"), ("Statement", "statement"))


def infer_document_type(filename: str, text: str) -> str:
    haystack = f"{filename} {text[:1500]}".lower()
    for doc_type, terms in DOC_TYPE_HINTS:
        if any(t in haystack for t in terms):
            return doc_type
    return "OTHER"


def _says(haystack: str, word: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(word)}s?(?![a-z])", haystack) is not None


def type_word(filename: str, text: str) -> str:
    """The kind of document as it may stand in a name. A private kind is just "Document"."""
    haystack = f"{filename} {text[:1500]}".lower().replace("_", " ")
    found = next((label for label, word in _PAPER_TYPES if _says(haystack, word)), None)
    if found is None:
        for doc_type, terms in DOC_TYPE_HINTS:
            if any(_says(haystack, term) for term in terms):
                if doc_type in ALWAYS_PRIVATE_TYPES:
                    return NO_TYPE
                found = _TYPE_WORDS[doc_type]
                break
    if found is None and _says(haystack, "letter"):
        found = "Letter"
    if found is None or _is_private(found):
        return NO_TYPE
    return found


def _is_private(words: str) -> bool:
    return detect_sensitivity("", words, "", False)


# ------------------------------------------------------------------------------------- the date
_DIGITS = {ord(chr(first + n)): str(n) for first in (0x0660, 0x06F0) for n in range(10)}
_URDU = "|".join(URDU_MONTHS)
_DATE = (
    r"\d{4}[\-/]\d{1,2}[\-/]\d{1,2}"
    r"|\d{1,2}[\-/.]\d{1,2}[\-/.](?:\d{4}|\d{2})"
    rf"|\d{{1,2}}{ORDINAL}\s+(?:of\s+)?[A-Za-z]{{3,9}}\.?,?\s+\d{{4}}"
    rf"|[A-Za-z]{{3,9}}\.?\s+\d{{1,2}}{ORDINAL},?\s+\d{{4}}"
    rf"|\d{{1,2}}\s+(?:{_URDU}),?\s*\d{{4}}"
)
# The label stands at the start of its line or cell, so "Due date" and "Date of birth" do not count.
_LABELLED = re.compile(
    r"(?im)(?:^|[|;,\t]|\s{2,})[ \t]*"
    r"(?P<label>invoice date|issue date|date of issue|dated|date|تاریخ)"
    rf"[ \t]*[:\-]?[ \t]*(?<![\d])({_DATE})(?!\d)"
)
# Words that make the date after them some other date, also when a line or a gap parts the two.
_OTHER_DATE = re.compile(
    r"(?i)(?:\b(?:due|expiry|expires?|expiration|birth|valid|until|end|renewal|renews?)"
    r"(?:\s+of)?|(?:پیدائش|اختتام|ختم|میعاد|تجدید|ادائیگی|آخری)(?:\s+کی)?)[\s:\-|;,]*$"
)
_URDU_DATE = re.compile(rf"^(\d{{1,2}})\s+({_URDU}),?\s*(\d{{4}})$")
_FIGURES = re.compile(r"^(\d{1,2})[\-/.](\d{1,2})[\-/.]\d{2,4}$")


def _read_date(written: str) -> date | None:
    """The day a written date means, or None when it could be read two ways."""
    if urdu := _URDU_DATE.match(written):
        month = URDU_MONTHS.index(urdu[2]) + 1
        return parse_date_string(f"{urdu[3]}-{month}-{urdu[1]}")
    if figures := _FIGURES.match(written):
        first, second = int(figures[1]), int(figures[2])
        if first <= 12 and second <= 12 and first != second:
            return None  # 03/04/2026
    return parse_date_string(written)


def document_date(text: str, today: date) -> date | None:
    """The one date the document gives itself, if it is sure."""
    found: set[date] = set()
    text = text.translate(_DIGITS)
    for match in _LABELLED.finditer(text):
        before = text[max(0, match.start("label") - 40) : match.start("label")]
        day = None if _OTHER_DATE.search(before) else _read_date(match[2])
        if day is None:
            return None
        if EARLIEST <= day <= today + timedelta(days=1):
            found.add(day)
    return found.pop() if len(found) == 1 else None


# -------------------------------------------------------------------------------- the templates
_TOKEN = re.compile(r"\{([^{}]*)\}")


def template_error(template: str, *, folder: bool) -> str | None:
    """Why a template cannot be saved, or None."""
    unknown = [t for t in _TOKEN.findall(template) if t not in TOKENS]
    if unknown:
        return f"{{{unknown[0]}}} is not a part a template can hold."
    if "{" in _TOKEN.sub("", template) or "}" in _TOKEN.sub("", template):
        return "A template has a brace with nothing to match it."
    if not folder:
        if "/" in template or "\\" in template:
            return "A name cannot hold a folder. Use the folder template for that."
        return None
    if template.startswith(("/", "\\")) or ":" in template:
        return (
            "The folder is made inside the project's folder, so give no drive and no first slash."
        )
    if any(part.strip() in {".", ".."} for part in re.split(r"[\\/]", template)):
        return "The folder cannot step out of the project's folder."
    if "{name}" in template:
        return "{name} belongs in the name, not in the folder."
    return None


# Not in a Windows name, or able to disguise how one reads.
_FORBIDDEN = re.compile('[<>:"/\\\\|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]')
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])$", re.IGNORECASE)
_NUMBERED = re.compile(r"(?:_\d+| \(\d+\))$")
_EDGES = " -_,"


def _clean(part: str) -> str:
    part = _FORBIDDEN.sub(" ", part)
    part = re.sub(r" {2,}", " ", part).strip(_EDGES).rstrip(" .")
    if _RESERVED.match(part.split(".", 1)[0].strip()):
        part = f"{part.split('.', 1)[0]}_{part[len(part.split('.', 1)[0]) :]}"
    return part


def _fill(template: str, values: dict[str, str]) -> str:
    return _TOKEN.sub(lambda m: values.get(m[1], ""), template)


# A date from the file moves on when the file is edited, so an earlier one still counts.
_ANY_DATE = {"date": r"\d{4}-\d{2}-\d{2}", "year": r"(?:19|20)\d{2}", "month": r"(?:0[1-9]|1[0-2])"}


def _already_named(stem: str, template: str, values: dict[str, str], *, any_date: bool) -> bool:
    """Whether the name already has the template's shape, so naming it again changes nothing."""
    pieces = _TOKEN.split(template)  # text, token, text, token, ... text
    if pieces[1::2] == ["name"] or pieces.count("name") > 1:
        return False
    shape = ""
    for i, piece in enumerate(pieces):
        if i % 2 == 0:
            shape += re.escape(piece)
        elif piece == "name":
            shape += "(.*)"
        elif any_date and piece in _ANY_DATE:
            shape += _ANY_DATE[piece]
        else:
            shape += re.escape(values[piece])
    # A number added because the name was taken is not part of the shape.
    return any(re.fullmatch(shape, text) for text in (stem, _NUMBERED.sub("", stem)))


def _old_name(stem: str, template: str, values: dict[str, str], *, any_date: bool) -> str:
    """What goes where {name} stands. A date or kind the name already starts with is not repeated."""
    used = _TOKEN.findall(template)
    leading = [
        _ANY_DATE["date"] if any_date and t == "date" else re.escape(values[t])
        for t in ("date", "type")
        if t in used and values[t]
    ]
    while True:
        for value in leading:
            if match := re.match(rf"(?i){value}(?=$|[{re.escape(_EDGES)}])", stem):
                stem = stem[match.end() :].lstrip(_EDGES)
                break
        else:
            return stem


# ------------------------------------------------------------------------------------ the answer
@dataclass(frozen=True)
class Wanted:
    folder_parts: tuple[str, ...]  # inside the project's folder; empty for no folder template
    filename: str  # with the file's own ending
    date_source: str | None  # "document" or "file", when a date was used
    notes: tuple[str, ...]  # in words, for the proposal


def wanted_name(
    filename: str,
    text: str,
    changed: datetime | None,
    *,
    project: str | None = None,
    folder_template: str | None = None,
    name_template: str | None = None,
    today: date | None = None,
) -> Wanted:
    """What this file would be called, and in which folders under its project.

    `changed` is the file's own changed time; `text` is what was read from it.
    """
    today = today or date.today()
    notes: list[str] = []
    day = document_date(text, today)
    source: str | None = "document" if day else "file"
    if day is None and changed is not None:
        day = changed.astimezone().date()  # this computer's clock, as the search filters use
    project_word = _clean(project or "")
    if project_word and _is_private(project_word):
        project_word = ""
        notes.append("The project's name is private, so it is left out.")
    values = {
        "year": f"{day.year:04}" if day else "",
        "month": f"{day.month:02}" if day else "",
        "date": day.isoformat() if day else "",
        "type": type_word(filename, text),
        "project": project_word,
    }
    used = set(_TOKEN.findall(f"{folder_template or ''}{name_template or ''}"))

    folder_parts: list[str] = []
    for segment in re.split(r"[\\/]", folder_template or ""):
        part = fit_name(_clean(_fill(segment, values)))
        if not part:
            continue
        if _is_private(part):
            notes.append("A private word or number is left out of the folder.")
            continue
        folder_parts.append(part)

    new_name = filename
    hidden = filename.startswith(".")
    if name_template and not hidden:
        suffix = Path(filename).suffix
        stem = filename[: len(filename) - len(suffix)]
        if _is_private(filename):
            notes.append("The name is private, so it stays as it is.")
        elif not _already_named(stem, name_template, values, any_date=source == "file"):
            old = ""
            if "{name}" in name_template:
                old = _old_name(stem, name_template, values, any_date=source == "file")
            built = _clean(_fill(name_template, {**values, "name": old}))
            candidate = fit_name(built, suffix) if built else filename
            if _is_private(candidate):
                notes.append("The new name would be private, so the name stays as it is.")
            else:
                new_name = candidate

    if day and used & {"year", "month", "date"}:
        notes.insert(
            0,
            "The date is from the document."
            if source == "document"
            else "The date is when the file was last changed.",
        )
    else:
        source = None
    return Wanted(tuple(folder_parts), new_name, source, tuple(notes))
