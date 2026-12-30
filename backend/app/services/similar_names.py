"""Names that look alike: a report for the person. Nothing is merged or renamed."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from difflib import SequenceMatcher

from app.db.words import compared_words

CLOSE = 0.88
# The stored "These are different" answers: pairs of ids.
DIFFERENT_KEY = "names_not_alike"
_ROMAN = re.compile(r"[ivx]{2,}")


def _words(name: str) -> list[str]:
    return [w[:-1] if len(w) >= 4 and w.endswith("s") else w for w in compared_words(name)]


def _counter_word(word: str) -> bool:
    """Tells a series apart: "A" and "B", "II" and "III", "2025" and "2026"."""
    return len(word) == 1 or bool(_ROMAN.fullmatch(word)) or any(c.isdigit() for c in word)


def _differ_by_a_counter(a: list[str], b: list[str]) -> bool:
    if len(a) == len(b):
        different = [w for pair in zip(a, b, strict=True) if pair[0] != pair[1] for w in pair]
    else:
        different = list(((Counter(a) - Counter(b)) + (Counter(b) - Counter(a))).elements())
    return any(_counter_word(word) for word in different)


def alike(names: Sequence[str]) -> Iterator[tuple[int, int]]:
    """The positions of each two names that look alike. Grows with the square of the count."""
    words = [_words(name) for name in names]
    joined = ["".join(w) for w in words]
    spaced = [" ".join(w) for w in words]
    matcher = SequenceMatcher(autojunk=False)
    for j in range(len(names)):
        matcher.set_seq2(spaced[j])  # what is worked out about it is kept for the whole row
        for i in range(j):
            if not joined[i] or not joined[j]:
                continue
            if joined[i] == joined[j]:
                yield i, j
                continue
            matcher.set_seq1(spaced[i])
            if matcher.real_quick_ratio() < CLOSE or matcher.quick_ratio() < CLOSE:
                continue
            if matcher.ratio() >= CLOSE and not _differ_by_a_counter(words[i], words[j]):
                yield i, j
