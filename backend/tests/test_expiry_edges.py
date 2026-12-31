"""Reading an expiry date: leap days, day and month, short years, several dates."""

from datetime import date

import pytest

from app.modules.expiry_dates.tracker import extract_expiry_regex


def found(text: str) -> date | None:
    result = extract_expiry_regex("notes.txt", text)
    return result["expires_on"] if result else None


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("Expiry date: 29 February 2028", date(2028, 2, 29)),
        ("Expiry date: 29/02/2028", date(2028, 2, 29)),
        ("Expiry date: 29/02/2027", None),
        ("Expiry date: February 2028", date(2028, 2, 29)),
        ("Expiry date: 02/2027", date(2027, 2, 28)),
    ],
)
def test_the_leap_day_and_a_month_without_a_day(text: str, day: date | None) -> None:
    assert found(text) == day


@pytest.mark.parametrize(
    ("written", "day"),
    [
        ("03/04/2027", date(2027, 4, 3)),  # day first
        ("04/13/2027", date(2027, 4, 13)),  # only one way to read it
        ("13/04/2027", date(2027, 4, 13)),
        ("13/13/2027", None),
        ("01/06/27", date(2027, 6, 1)),
    ],
)
def test_day_and_month_and_two_digit_years(written: str, day: date | None) -> None:
    assert found(f"Valid until: {written}") == day


def test_valid_from_is_passed_over_for_valid_until() -> None:
    text = "Valid from: 01/01/2030\nValid until: 31/12/2027"
    assert found(text) == date(2027, 12, 31)


def test_an_issue_date_beside_the_expiry_is_passed_over() -> None:
    text = "Date of issue: 05/05/2031   Date of expiry: 04/05/2027"
    assert found(text) == date(2027, 5, 4)


def test_an_impossible_date_does_not_hide_a_good_one() -> None:
    assert found("Valid until 31/02/2028. Policy end: 01/03/2028") == date(2028, 3, 1)


def test_of_several_expiry_dates_the_latest_counts() -> None:
    text = "Warranty ends 10 May 2027. Cover ends 10 May 2029. Term ends 10 May 2028."
    assert found(text) == date(2029, 5, 10)


def test_a_date_with_no_expiry_words_is_not_an_expiry() -> None:
    assert found("Meeting on 10 May 2029 at noon") is None
