"""Ids that arrive as text."""

from __future__ import annotations

import uuid
from typing import Any


def parse_uuid_safe(value: Any) -> uuid.UUID | None:
    """Safely parse a UUID value, returning None if malformed."""
    if value is None:
        return None
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None
