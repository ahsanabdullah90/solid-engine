"""An answer is checked against its sources before it is shown."""

from __future__ import annotations

import pytest

from app.modules.chat.checked import NOT_FOUND, check_answer, removed_note

SOURCES = [
    "[1] insurance.pdf (p.2)\nCover ends on 03/05/2026. Premium Rs. 12,500 a year.",
    "[2] notes.txt\nThe dentist is Dr. A. Khan. کرایہ ۲۵۰۰۰ روپے",
]


@pytest.mark.parametrize(
    "answer",
    [
        "The cover ends on 3 May 2026 [1].",
        "The premium is Rs. 12500.00 a year. [1]",
        "Dr. A. Khan is the dentist [2].",
        "کرایہ 25,000 روپے ہے [2]۔",  # noqa: RUF001
        "Both are on file [1, 2].",
    ],
)
def test_a_sentence_its_source_backs_is_kept(answer: str) -> None:
    assert check_answer(answer, SOURCES) == (answer, 0)


@pytest.mark.parametrize(
    "answer",
    [
        "The cover ends on 3 May 2026.",  # no source
        "The cover ends on 3 May 2026 [7].",  # no such source
        "The premium is Rs. 13,500 [1].",  # a made-up amount
        "The cover ends in June 2026 [1].",  # another month
        "The premium is Rs. 12,500 [2].",  # in another source than the one named
        "The files do not say.",
    ],
)
def test_a_sentence_its_source_does_not_back_is_removed(answer: str) -> None:
    assert check_answer(answer, SOURCES) == ("", 1)


def test_an_ai_that_finds_nothing_is_passed_on() -> None:
    assert check_answer("Not found in your files", SOURCES) == (NOT_FOUND, 0)
    assert check_answer(f" {NOT_FOUND} ", SOURCES) == (NOT_FOUND, 0)
    assert check_answer("Not found in your files [1].", SOURCES) == (NOT_FOUND, 0)


RENT = "\u06a9\u0631\u0627\u06cc\u06c1"
MARCH, APRIL = "\u0645\u0627\u0631\u0686", "\u0627\u067e\u0631\u06cc\u0644"
MORE = [f"[{n}] file{n}.txt\nNothing." for n in range(1, 10)] + [
    f"[10] rent.pdf (p.7 \u00b7 Terms)\nSigned on 12.03.2026. The rent is Rs 5. {RENT} {MARCH}"
]


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        ("It was signed on 12 March 2026 [1,10].", True),
        ("The rent is Rs 5 million [10].", False),
        ("The rent is fifty lakh [10].", False),
        ("There are 7 invoices [10].", False),
        (f"{RENT} {MARCH} [10]\u06d4", True),
        (f"{RENT} {APRIL} [10]\u06d4", False),
    ],
)
def test_figures_dates_and_scales_are_compared(answer: str, kept: bool) -> None:
    assert check_answer(answer, MORE) == ((answer, 0) if kept else ("", 1))


def test_an_urdu_sentence_with_no_space_before_it_is_checked_on_its_own() -> None:
    backed = f"{RENT} 5 [10]\u06d4"
    assert check_answer(f"{backed}{RENT} 9\u06d4", MORE) == (backed, 1)


def test_only_the_failing_sentences_go_and_the_list_keeps_its_shape() -> None:
    answer = (
        "Here is what I found:\n\n- Cover ends 3 May 2026 [1].\n"
        "- It costs 99 [1].\n2. The dentist is Dr. A. Khan [2]. He is 40."
    )
    text, removed = check_answer(answer, SOURCES)
    assert text == "- Cover ends 3 May 2026 [1].\n2. The dentist is Dr. A. Khan [2]."
    assert removed == 3
    assert removed_note(removed) == "3 sentences were removed: not backed by the files named."
    assert removed_note(0) is None
