"""Checks an AI's answer against the passages it was given, before anyone sees it.

Plain code, no second AI. A sentence stays only if it names a source that exists, and every
number, date and amount in it is in that source. It proves a sentence points at text that holds
its figures, not that the sentence reads the text correctly.
"""

from __future__ import annotations

import re

NOT_FOUND = "Not found in your files."

_SOURCE = re.compile(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]")
# A sentence ends at . ! ? (also the Urdu ones), with its sources, before a new one.
# Urdu is often written with no space after its full stop or question mark.
_END = re.compile(
    r"(?<=[.!?\u06d4\u061f])((?:[ \t]*\[\s*\d+(?:\s*,\s*\d+)*\s*\])*)"
    r"(?:[ \t]+|(?<=[\u06d4\u061f]))(?![\[ \t])"
)
_SHORT_FORMS = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Rs|No|St|vs|approx|e\.g|i\.e)|\b[A-Z])\.$")
_LIST_MARK = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+")
_DIGITS = {ord(chr(first + n)): str(n) for first in (0x0660, 0x06F0) for n in range(10)}
# Arabic forms of letters, so that a word is the same however it was typed.
_DIGITS.update(
    {ord(a): b for a, b in zip("\u0643\u064a\u0649\u0647", "\u06a9\u06cc\u06cc\u06c1", strict=True)}
)
_GROUPED = re.compile(r"(?<=\d)[,\u066c](?=\d{2,3}(?!\d))")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_URDU_MONTHS = [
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
_MONTH = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    + "|".join(_URDU_MONTHS)
    + r")\b",
    re.IGNORECASE,
)
# "may" is also a verb: it is a month only beside a number.
_DATE_MAY = re.compile(r"\d(?:st|nd|rd|th)?\s+may\b|\bmay\s+\d", re.IGNORECASE)
_NUMERIC_DATE = re.compile(r"\b(\d{1,4})[-/.](\d{1,2})[-/.](\d{1,4})\b")
# "5 million" is not "5": the word that scales a number must be in the source too.
_SCALE = re.compile(
    r"\b(hundred|thousand|lakh|lac|crore|million|billion|\u06c1\u0632\u0627\u0631|"
    r"\u0644\u0627\u06a9\u06be|\u06a9\u0631\u0648\u0691)s?\b",
    re.IGNORECASE,
)
_PAGE_MARK = re.compile(r"(?<=\()p\.\d+")


def _plain(text: str) -> str:
    return _GROUPED.sub("", text.translate(_DIGITS))


def _numbers(text: str) -> set[str]:
    """Every number, written one way: no thousands marks, no leading or trailing zeros."""
    found = set()
    # The parts of a date are three numbers: "12.03.2026" holds 12, 3 and 2026.
    apart = _NUMERIC_DATE.sub(r"\1 \2 \3", _plain(text))
    for number in _NUMBER.findall(apart):
        whole, _, part = number.partition(".")
        part = part.rstrip("0")
        found.add(f"{int(whole)}.{part}" if part else str(int(whole)))
    return found


def _month(word: str) -> int:
    if word in _URDU_MONTHS:
        return _URDU_MONTHS.index(word) + 1
    return _MONTHS.index(word[:3].lower()) + 1


def _months_named(text: str) -> set[int]:
    months = set()
    for match in _MONTH.finditer(text):
        word = match.group(1)
        if word.lower() != "may" or _DATE_MAY.search(text):
            months.add(_month(word))
    return months


def _months_in(source: str) -> set[int]:
    """The months a source holds, by name or as part of a date written in figures."""
    months = {_month(m.group(1)) for m in _MONTH.finditer(source)}
    for first, second, _ in _NUMERIC_DATE.findall(source):
        parts = [second] if len(first) == 4 else [first, second]
        months |= {int(part) for part in parts if 1 <= int(part) <= 12}
    return months


def _scales(text: str) -> set[str]:
    return {word.lower().replace("lac", "lakh") for word in _SCALE.findall(text)}


def _sentences(line: str) -> list[str]:
    pieces: list[str] = []
    start = 0
    for end in _END.finditer(line):
        sentence = line[start : end.start()] + end.group(1)
        following = line[end.end() : end.end() + 1]
        if _SHORT_FORMS.search(line[start : end.start()]) or following.islower():
            continue
        pieces.append(sentence)
        start = end.end()
    pieces.append(line[start:])
    return [piece for piece in pieces if piece.strip()]


def _holds(sentence: str, sources: list[str]) -> bool:
    # The source numbers are read first: "[1,10]" is two of them, not the number 110.
    written = sentence.translate(_DIGITS)
    cited = {int(n) for group in _SOURCE.findall(written) for n in group.split(",")}
    if not cited or not all(1 <= number <= len(sources) for number in cited):
        return False
    said = _plain(_SOURCE.sub(" ", written))
    named = "\n".join(sources[number - 1] for number in sorted(cited))
    source = _plain(_PAGE_MARK.sub("", named))  # a page number is not a figure of the file
    return (
        _numbers(said) <= _numbers(source)
        and _months_named(said) <= _months_in(source)
        and _scales(said) <= _scales(source)
    )


def says_not_found(answer: str) -> bool:
    # Also with a source number behind it: there is no source to show for what is not there.
    said = _SOURCE.sub("", answer.translate(_DIGITS))
    return said.strip().strip('"').rstrip(" .").lower() == NOT_FOUND.rstrip(".").lower()


def check_answer(answer: str, sources: list[str]) -> tuple[str, int]:
    """(what may be shown, how many sentences were removed). ``sources[0]`` is source [1].

    An AI that says the files do not hold the answer is passed on as ``NOT_FOUND``. With every
    sentence removed the text is empty: that says nothing about what the files hold.
    """
    if says_not_found(answer):
        return NOT_FOUND, 0
    kept_lines: list[str] = []
    removed = 0
    for line in answer.splitlines():
        if not line.strip():
            kept_lines.append("")
            continue
        mark = _LIST_MARK.match(line)
        lead = mark.group(0) if mark else ""
        kept = []
        for sentence in _sentences(line[len(lead) :]):
            if _holds(sentence, sources):
                kept.append(sentence.strip())
            else:
                removed += 1
        if kept:
            kept_lines.append(lead + " ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip(), removed


def removed_note(removed: int) -> str | None:
    if not removed:
        return None
    what = "1 sentence was" if removed == 1 else f"{removed} sentences were"
    return f"{what} removed: not backed by the files named."
