"""Hold a route's real answer against its response model.

The models allow unknown fields so that the running app never loses one. Here an unknown
field fails, or the generated types would stay incomplete without anyone seeing it.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel


def assert_answer(model: type[BaseModel], answer: Any) -> None:
    """Every field has its model's type, none is missing and none is unnamed."""
    parsed = model.model_validate_json(json.dumps(answer), strict=True)
    unnamed = list(_unnamed(parsed, model.__name__))
    assert not unnamed, f"fields the model does not name: {unnamed}"


def _unnamed(value: Any, where: str):
    if isinstance(value, BaseModel):
        for name in value.model_extra or {}:
            yield f"{where}.{name}"
        for name in type(value).model_fields:
            yield from _unnamed(getattr(value, name), f"{where}.{name}")
    elif isinstance(value, list):
        for item in value:
            yield from _unnamed(item, f"{where}[]")
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from _unnamed(item, f"{where}.{name}")
