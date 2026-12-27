"""Writes that record what the app noticed about a file, which is not a change to the file."""

from __future__ import annotations

from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.db.models import Asset


async def record_without_a_change(db: AsyncSession, asset: Asset, **values: Any) -> None:
    """Store `values` on the asset and leave its change time as the database has it.

    The database's own value is kept, not the one read earlier: another session may have changed
    it since, and it is the clock for how long a file has been in quarantine.
    """
    await db.execute(
        update(Asset)
        .where(Asset.id == asset.id)
        .values(**values, updated_at=Asset.updated_at)
        .execution_options(synchronize_session=False)
    )
    for name, value in values.items():
        set_committed_value(asset, name, value)
