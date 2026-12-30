"""The words a person reads about how a file was sorted."""

from __future__ import annotations

from app.answer import NO_AI_SUMMARY, OLD_GUESS_SUMMARY, shown_summary


def test_a_stored_old_text_is_shown_in_the_new_words() -> None:
    assert (
        shown_summary(OLD_GUESS_SUMMARY, private=False)
        == "Not sorted yet: no AI looked at this file."
    )


def test_a_private_file_keeps_its_own_words() -> None:
    assert shown_summary(OLD_GUESS_SUMMARY, private=True) == OLD_GUESS_SUMMARY


def test_every_other_text_is_shown_as_it_is() -> None:
    assert shown_summary(NO_AI_SUMMARY, private=False) == NO_AI_SUMMARY
    assert shown_summary(None, private=False) is None
