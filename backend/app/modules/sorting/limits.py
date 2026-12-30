"""When a project's own filing limit is worth proposing (8B).

Plain counting: no disk, database or network. Nothing is changed by this; the owner applies or
refuses a proposal. A limit only decides about filing without asking.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

LOWEST = 0.85  # no project's limit goes below the general one
STEPS = (LOWEST, 0.87, 0.89, 0.91, 0.93, 0.95, 0.97)
HIGHEST = STEPS[-1]  # a rule's answer counts as 0.98, so a higher limit would stop rules
CLOUD_METHODS = ("deepseek", "claude")  # rules and local AI say nothing about this limit
ENOUGH_JUDGED = 30  # answers of the project before anything is proposed
ENOUGH_ABOVE = 20  # of them at or above the proposed step
RIGHT_SHARE = 0.95


@dataclass(frozen=True)
class Count:
    right: int
    judged: int

    @property
    def good(self) -> bool:
        return self.judged >= ENOUGH_ABOVE and self.right >= RIGHT_SHARE * self.judged


@dataclass(frozen=True)
class Proposal:
    present: float
    proposed: float
    at_present: Count
    at_proposed: Count


def _count(answers: Sequence[tuple[float, bool]], step: float) -> Count:
    above = [right for confidence, right in answers if confidence >= step]
    return Count(sum(above), len(above))


def _steps(general: float) -> tuple[float, ...]:
    """The general limit (a setting, so it may be raised) and the steps above it."""
    return (general, *(step for step in STEPS if step > general))


def none_good(answers: Sequence[tuple[float, bool]], general: float = LOWEST) -> bool:
    """Enough answers to say something, and no step was right often enough."""
    return len(answers) >= ENOUGH_JUDGED and not any(
        _count(answers, step).good for step in _steps(general)
    )


def propose(
    answers: Sequence[tuple[float, bool]], present: float, general: float = LOWEST
) -> Proposal | None:
    """The lowest step that was right often enough, when the present limit is not.

    `answers` are the project's judged cloud-AI answers as (how sure, right). No step below the
    general limit is offered. None: too few, no step is good enough, or the present limit
    already does what is asked of it.
    """
    if len(answers) < ENOUGH_JUDGED or _count(answers, present).good:
        return None
    for step in _steps(general):
        at_step = _count(answers, step)
        if step != present and at_step.good:
            return Proposal(present, step, _count(answers, present), at_step)
    return None
