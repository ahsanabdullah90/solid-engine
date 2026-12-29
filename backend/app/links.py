"""Links between parts of the app that may not import each other.

A part asks a link for what it needs. `app/module_registry.py` fills every link in one place
(`fill_links`), which the API and the worker call when they start. Asking an empty link raises,
so missing wiring shows as an error and is never read as "off". A link does not check the module
switches: the caller does that, the same as with a direct call.
A link keeps the function given at filling: a test that patches it in its module must also refill
the link (monkeypatch the link's value, so that it is undone).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ActionProposal, Asset

T = TypeVar("T")


class LinkEmpty(RuntimeError):
    pass


class Link(Generic[T]):
    def __init__(self, name: str) -> None:
        self.name = name
        self._value: T | None = None

    def fill(self, value: T) -> None:
        self._value = value

    def get(self) -> T:
        if self._value is None:
            raise LinkEmpty(f"The link '{self.name}' is empty: fill_links() was not called.")
        return self._value


@dataclass(frozen=True)
class BackupFacts:
    """What System Check reports about backups."""

    is_cloud_target: Callable[[str], bool]
    restic_is_set_up: Callable[[], bool]
    # folders with copies from before each computer had its own backup folder
    old_copies: Callable[[], Awaitable[list[str]]]


backup_facts: Link[BackupFacts] = Link("backup facts")

# Rules, asked by sorting. `match_rules(db, full_path=, filename=, ext=, preview=)` gives the
# classification a rule decides, or None.
match_rules: Link[Callable[..., Awaitable[dict[str, Any] | None]]] = Link("match rules")
learn_from_approval: Link[Callable[[AsyncSession, Asset, ActionProposal], Awaitable[None]]] = Link(
    "learn from an approval"
)
