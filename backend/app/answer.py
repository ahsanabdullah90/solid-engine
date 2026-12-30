"""The base of every part of an API answer. Core, so a module can name its own answers."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Answer(BaseModel):
    """A part of an answer. A field that may be empty is `| None`.

    Only a field that some answers leave out has a default, and its route does not send it then.
    """

    model_config = ConfigDict(extra="allow")


# What a file's summary said before, when no AI had looked at it. Stored texts stay as they are.
OLD_GUESS_SUMMARY = "Classified locally (privacy-protected fallback)."
NO_AI_SUMMARY = "Not sorted yet: no AI is set up."
AI_DID_NOT_SORT_SUMMARY = "Not sorted yet: the AI did not sort this file."


def shown_summary(summary: str | None, *, private: bool) -> str | None:
    """A file's summary in today's words. A private file keeps the words it has."""
    if summary == OLD_GUESS_SUMMARY and not private:
        return "Not sorted yet: no AI looked at this file."
    return summary
