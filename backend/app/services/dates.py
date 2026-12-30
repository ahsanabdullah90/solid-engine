"""The date shapes and month names found in documents, read one way by every feature."""

from __future__ import annotations

import calendar
import re
from datetime import date

ORDINAL = r"(?:st|nd|rd|th)?"
URDU_MONTHS = [
    "\u062c\u0646\u0648\u0631\u06cc",
    "\u0641\u0631\u0648\u0631\u06cc",
    "\u0645\u0627\u0631\u0686",
    "\u0627\u067e\u0631\u06cc\u0644",
    "\u0645\u0626\u06cc",
    "\u062c\u0648\u0646",
    "\u062c\u0648\u0644\u0627\u0626\u06cc",
    "\u0627\u06af\u0633\u062a",
    "\u0633\u062a\u0645\u0628\u0631",
    "\u0627\u06a9\u062a\u0648\u0628\u0631",
    "\u0646\u0648\u0645\u0628\u0631",
    "\u062f\u0633\u0645\u0628\u0631",
]

_ISO_RE = re.compile(r"^(\d{4})[\-/.](\d{1,2})[\-/.](\d{1,2})$")
_NUM_RE = re.compile(r"^(\d{1,2})[\-/.](\d{1,2})[\-/.](\d{2}|\d{4})$")
_MONTH_NUM_RE = re.compile(r"^(\d{1,2})[\-/.](\d{4})$")
_DMY_RE = re.compile(
    rf"^(\d{{1,2}}){ORDINAL}\s+(?:of\s+)?([A-Za-z]{{3,9}})\.?,?\s+(\d{{4}})$", re.I
)
_MDY_RE = re.compile(rf"^([A-Za-z]{{3,9}})\.?\s+(\d{{1,2}}){ORDINAL},?\s+(\d{{4}})$", re.I)
_MY_RE = re.compile(r"^([A-Za-z]{3,9})\.?,?\s+(\d{4})$")


def month_number(word: str) -> int | None:
    w = word.lower().rstrip(".")
    if w == "sept":
        return 9
    if len(w) < 3:
        return None
    for i in range(1, 13):
        if calendar.month_name[i].lower().startswith(w):
            return i
    return None


def make_date(year: int, month: int, day: int | None) -> date | None:
    """A real date in range; ``day=None`` means the last day of that month."""
    if year < 100:
        year += 2000
    try:
        if day is None:
            day = calendar.monthrange(year, month)[1]
        return date(year, month, day)
    except ValueError:
        return None


def parse_date_string(raw: str) -> date | None:
    """Parse the date shapes found in documents. Numeric dates are day-first unless unambiguous."""
    s = re.sub(r"\s+", " ", raw.strip()).strip(" ,.")
    if m := _ISO_RE.match(s):
        return make_date(int(m[1]), int(m[2]), int(m[3]))
    if m := _NUM_RE.match(s):
        a, b = int(m[1]), int(m[2])
        day, month = (b, a) if b > 12 >= a else (a, b)
        return make_date(int(m[3]), month, day)
    if m := _MONTH_NUM_RE.match(s):
        return make_date(int(m[2]), int(m[1]), None)
    if m := _DMY_RE.match(s):
        named = month_number(m[2])
        return make_date(int(m[3]), named, int(m[1])) if named else None
    if m := _MDY_RE.match(s):
        named = month_number(m[1])
        return make_date(int(m[3]), named, int(m[2])) if named else None
    if m := _MY_RE.match(s):
        named = month_number(m[1])
        return make_date(int(m[2]), named, None) if named else None
    return None
