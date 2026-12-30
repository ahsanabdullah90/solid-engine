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
_END = re.compile(
    r"(?<=[.!?\u06d4\u061f])((?:[ \t]*\[\s*\d+(?:\s*,\s*\d+)*\s*\])*)[ \t]+(?![\[ \t])"
)
_SHORT_FORMS = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Rs|No|St|vs|approx|e\.g|i\.e)|\b[A-Z])\.$")
_LIST_MARK = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+")
_DIGITS = {ord(chr(first + n)): str(n) for first in (0x0660, 0x06F0) for n in range(10)}
_GROUPED = re.compile(r"(?<=\d)[,\u066c](?=\d{2,3}(?!\d))")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
    re.IGNORECASE,
)
# "may" is also a verb: it is a month only beside a number.
_DATE_MAY = re.compile(r"\d(?:st|nd|rd|th)?\s+may\b|\bmay\s+\d", re.IGNORECASE)
_NUMERIC_DATE = re.compile(r"\b(\d{1,4})[-/.](\d{1,2})[-/.](\d{1,4})\b")


def _plain(text: str) -> str:
    return _GROUPED.sub("", text.translate(_DIGITS))


def _numbers(text: str) -> set[str]:
    """Every number, written one way: no thousands marks, no leading or trailing zeros."""
    found = set()
    for number in _NUMBER.findall(_plain(text)):
        whole, _, part = number.partition(".")
        part = part.rstrip("0")
        found.add(f"{int(whole)}.{part}" if part else str(int(whole)))
    return found


def _months_named(text: str) -> set[int]:
    months = set()
    for match in _MONTH.finditer(text):
        number = _MONTHS.index(match.group(1)[:3].lower()) + 1
        if number != 5 or _DATE_MAY.search(text):
            months.add(number)
    return months


def _months_in(source: str) -> set[int]:
    """The months a source holds, by name or as part of a date written in figures."""
    months = {_MONTHS.index(m.group(1)[:3].lower()) + 1 for m in _MONTH.finditer(source)}
    for first, second, third in _NUMERIC_DATE.findall(_plain(source)):
        parts = [second] if len(first) == 4 else [first, second]
        months |= {int(part) for part in parts if 1 <= int(part) <= 12}
        del third
    return months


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
    cited = {
        int(number) for group in _SOURCE.findall(_plain(sentence)) for number in group.split(",")
    }
    if not cited or not all(1 <= number <= len(sources) for number in cited):
        return False
    said = _SOURCE.sub(" ", _plain(sentence))
    source = "\n".join(sources[number - 1] for number in sorted(cited))
    return _numbers(said) <= _numbers(source) and _months_named(said) <= _months_in(source)


def check_answer(answer: str, sources: list[str]) -> tuple[str, int]:
    """(what may be shown, how many sentences were removed). ``sources[0]`` is source [1].

    With nothing left the text is ``NOT_FOUND``.
    """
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
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
    return (text or NOT_FOUND), removed


def removed_note(removed: int) -> str | None:
    if not removed:
        return None
    what = "1 sentence was" if removed == 1 else f"{removed} sentences were"
    return f"{what} removed: not backed by the files named."
