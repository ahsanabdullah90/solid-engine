"""The database's way of cutting text into words for search.

PostgreSQL's "simple" full-text setting, after one change of the text: punctuation becomes a space
(so ``car_insurance.pdf`` and ``12345-1234567-1`` are several words), the Arabic and Urdu forms of
one letter become one, Arabic digits become 0 to 9, and vowel signs are left out. The same change
is made to the text kept and to the question, because both go through ``se_search_words``.
"""

from __future__ import annotations

import re
import string
import unicodedata


class NotEnoughRoom(RuntimeError):
    """The database update was not started; the message says what to do."""


# Written differently in Arabic and Urdu keyboards and files; each pair is read as the second.
_LETTERS = {
    "\u0643": "\u06a9",  # kaf
    "\u064a": "\u06cc",  # yeh
    "\u0649": "\u06cc",  # alef maksura
    "\u0647": "\u06c1",  # heh
    "\u06c3": "\u06c1",  # teh marbuta goal
    "\u0623": "\u0627",  # alef with hamza above
    "\u0625": "\u0627",  # alef with hamza below
}
_DIGITS = {chr(first + n): str(n) for first in (0x0660, 0x06F0) for n in range(10)}
_PUNCTUATION = string.punctuation + (
    "\u00a0\u00ab\u00bb\u060c\u061b\u061f\u066a\u066b\u066c\u06d4"
    "\u2010\u2011\u2012\u2013\u2014\u2015\u2018\u2019\u201c\u201d\u2022\u2026"
)
# Left out altogether: Arabic vowel signs, tatweel, joiners and direction marks.
_LEFT_OUT = "".join(map(chr, range(0x064B, 0x0660))) + (
    "\u0670\u0640\u00ad\u200c\u200d\u200e\u200f\ufeff"
)


def _sql_text(value: str) -> str:
    return "E'" + "".join(f"\\u{ord(c):04x}" for c in value) + "'"


_MAPPED = {**_LETTERS, **_DIGITS, **dict.fromkeys(_PUNCTUATION, " ")}
_FROM = _sql_text("".join(_MAPPED) + _LEFT_OUT)  # what has no partner in the second is deleted
_TO = _sql_text("".join(_MAPPED.values()))

_PYTHON_FORM = str.maketrans({**_MAPPED, **dict.fromkeys(_LEFT_OUT, "")})
# Words so common in a question that finding them says nothing: English, Urdu in Latin letters
# and Urdu.
_COMMON = frozenset(
    (
        "a about am an and any are as at be been being but by can could did do does file "
        "files for from had has have he her his how i if in into is it its many may me "
        "might much my of on or our shall she should that the their them there these they "
        "this those to was we were what when where which who whose why will with would "
        "you your "
        "aur hai hain ho hoga ka kab kahan kaise kaun ke ki kis kitna kitne kitni ko kya kyun mein mera mere meri ne par se tha the thi woh ya yeh "
        "\u0627\u0648\u0631 \u06c1\u06d2 \u06c1\u06cc\u06ba \u06c1\u0648 "
        "\u06c1\u0648\u06af\u0627 \u06a9\u0627 \u06a9\u0628 \u06a9\u06c1\u0627\u06ba "
        "\u06a9\u06cc\u0633\u06d2 \u06a9\u0648\u0646 \u06a9\u06d2 \u06a9\u06cc "
        "\u06a9\u0633 \u06a9\u062a\u0646\u0627 \u06a9\u062a\u0646\u06d2 "
        "\u06a9\u062a\u0646\u06cc \u06a9\u0648 \u06a9\u06cc\u0627 "
        "\u06a9\u06cc\u0648\u06ba \u0645\u06cc\u06ba \u0645\u06cc\u0631\u0627 "
        "\u0645\u06cc\u0631\u06d2 \u0645\u06cc\u0631\u06cc \u0646\u06d2 \u067e\u0631 "
        "\u0633\u06d2 \u062a\u06be\u0627 \u062a\u06be\u06d2 \u062a\u06be\u06cc "
        "\u0648\u06c1 \u06cc\u0627 \u06cc\u06c1 \u0628\u06be\u06cc"
    ).split()
)
MAX_QUESTION_WORDS = 12


def compared_words(text: str) -> list[str]:
    """The words of a name for telling two apart: cut as search cuts them, accents left out."""
    plain = unicodedata.normalize("NFKD", text).translate(_PYTHON_FORM)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold().split()


def question_words(question: str) -> list[str]:
    """The question's words, cut as the database cuts them; common English ones are left out."""
    words = dict.fromkeys(question.translate(_PYTHON_FORM).lower().split())
    kept = [w for w in words if len(w) > 1 and w not in _COMMON]
    return (kept or list(words))[:MAX_QUESTION_WORDS]


_BETWEEN_WORDS = re.compile(r"([\s" + re.escape(_PUNCTUATION) + r"]+)")


def passage_parts(text: str, words: list[str], *, max_chars: int = 600) -> list[tuple[str, bool]]:
    """The piece of a passage around the question's words, in parts: (text, is one of the words).

    A word counts as it does in the search: written the same after the changes above, or, from
    three letters on, starting with the question's word. The text itself is shown unchanged.
    """
    pieces = _BETWEEN_WORDS.split(text.strip())
    marked = [
        bool(form) and any(form == w or (len(w) >= 3 and form.startswith(w)) for w in words)
        for form in (piece.translate(_PYTHON_FORM).lower() for piece in pieces)
    ]
    first = next((n for n, found in enumerate(marked) if found), 0)
    start, before = first, 0
    while start > 0 and before + len(pieces[start - 1]) <= max_chars // 4:
        start -= 1
        before += len(pieces[start])
    parts: list[tuple[str, bool]] = [("... ", False)] if start else []
    length = 0
    for piece, found in zip(pieces[start:], marked[start:], strict=True):
        if length + len(piece) > max_chars:
            parts.append((piece[: max_chars - length] + " ...", found))
            break
        length += len(piece)
        if not piece:
            continue
        if parts and not found and not parts[-1][1]:
            parts[-1] = (parts[-1][0] + piece, False)
        else:
            parts.append((piece, found))
    return parts


WORDS_FUNCTION = f"""
CREATE OR REPLACE FUNCTION se_search_words(t text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT translate(coalesce(t, ''), {_FROM}, {_TO})
$$
"""

# Any of the question's words; a word of three letters or more also finds longer ones.
QUERY_FUNCTION = r"""
CREATE OR REPLACE FUNCTION se_search_query(q text) RETURNS tsquery
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT to_tsquery('simple'::regconfig, coalesce(string_agg(
        '''' || w || '''' || CASE WHEN length(w) >= 3 THEN ':*' ELSE '' END, ' | '), ''))
    FROM regexp_split_to_table(public.se_search_words(q), '\s+') AS w
    WHERE w <> ''
$$
"""

CHUNK_WORDS = (
    "to_tsvector('simple'::regconfig, se_search_words(coalesce(heading, '') || ' ' || content))"
)
NAME_WORDS = "to_tsvector('simple'::regconfig, se_search_words(filename))"
