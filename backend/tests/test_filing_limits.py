"""A project's own filing limit: when one is proposed."""

from __future__ import annotations

from app.modules.sorting.limits import Count, propose


def _answers(confidence: float, right: int, wrong: int = 0) -> list[tuple[float, bool]]:
    return [(confidence, True)] * right + [(confidence, False)] * wrong


def test_29_judged_answers_propose_nothing() -> None:
    assert propose(_answers(0.86, 0, 9) + _answers(0.92, 20), 0.85) is None


def test_the_lowest_step_that_was_right_often_enough_is_proposed() -> None:
    answers = _answers(0.86, 5, 5) + _answers(0.92, 24)

    proposal = propose(answers, 0.85)

    assert proposal is not None
    assert (proposal.proposed, proposal.at_proposed) == (0.87, Count(24, 24))
    assert proposal.at_present == Count(29, 34)


def test_a_limit_that_already_does_it_is_left_alone() -> None:
    assert propose(_answers(0.92, 40), 0.85) is None
    assert propose(_answers(0.86, 0, 9) + _answers(0.92, 24), 0.91) is None


def test_a_step_with_too_few_answers_is_not_proposed() -> None:
    assert propose(_answers(0.86, 0, 20) + _answers(0.92, 19), 0.85) is None


def test_a_high_limit_with_too_few_answers_above_it_may_be_lowered() -> None:
    proposal = propose(_answers(0.90, 30), 0.97)

    assert proposal is not None and proposal.proposed == 0.85


def test_a_raised_general_limit_leaves_out_every_step_below_it() -> None:
    answers = _answers(0.92, 40)

    assert propose(answers, 0.90, general=0.90) is None  # not "down to 0.85"
    proposal = propose(_answers(0.91, 30), 0.97, general=0.90)
    assert proposal is not None and proposal.proposed == 0.90  # back to the general one
