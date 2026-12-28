"""The last look before a cloud send: the folder may have been made private during the run."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable
from typing import Protocol

from app.db.models import Asset, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.modules.sorting.state import FileProcessingState


class Node(Protocol):
    """A step of the sorting graph; LangGraph passes the state by the name `state`."""

    def __call__(self, state: FileProcessingState) -> Awaitable[FileProcessingState]: ...


async def _folder_now_private(asset_id: str | None) -> bool:
    """Read again, not from the run's state. A file or folder that is gone is not sent either."""
    if not asset_id:
        return False
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        root = await db.get(WatchedRoot, asset.root_id) if asset else None
    return root is None or bool(root.local_only)


def unless_now_private(node: Node, tried: str) -> Node:
    """A cloud node that does nothing, and says it was tried, if the folder is private by now."""

    async def gated(state: FileProcessingState) -> FileProcessingState:
        if await _folder_now_private(state.get("asset_id")):
            return {tried: True}  # type: ignore[misc]
        return await node(state)

    return gated
