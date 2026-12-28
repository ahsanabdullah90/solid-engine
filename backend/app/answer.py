"""The base of every part of an API answer. Core, so a module can name its own answers."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Answer(BaseModel):
    """A part of an answer. A field that may be empty is `| None`.

    Only a field that some answers leave out has a default, and its route does not send it then.
    """

    model_config = ConfigDict(extra="allow")
