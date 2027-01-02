"""Which modules are switched off. The list of modules is in app/module_registry.py.

One `app_settings` row holds the keys that are off, so the API and the worker see the same
answer. No row means every module is on. A row that cannot be read is an error: nothing may
assume a module is on.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset
from app.db.models_system import AppSetting

logger = logging.getLogger("solid_engine.module_state")

OFF_KEY = "modules_off"
# A mark of its own for a cloud send the owner approved while Sorting was off.
CLOUD_SEND_MARK = "cloud-send"
# A file the app sorted by itself because the cloud AI did not answer.
CLOUD_AGAIN_MARK = "cloud-again"
# The last sort of such a file was stopped by the daily spending limit, which is not its fault.
CLOUD_LIMIT_MARK = "cloud-limit"
# When the cloud AI last gave any answer, also a refusal (seconds since 1970). It tells a file
# that keeps failing from a cloud that is down.
CLOUD_ANSWERED_KEY = "cloud_answered_at"


class ModuleStateUnreadable(RuntimeError):
    """The stored list of switched-off modules is not a list of names."""


async def off_modules(db: AsyncSession) -> frozenset[str]:
    row = await db.get(AppSetting, OFF_KEY, populate_existing=True)
    if row is None:
        return frozenset()
    value = row.value
    if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
        raise ModuleStateUnreadable("The list of switched-off modules cannot be read.")
    return frozenset(value)


async def is_on(db: AsyncSession, module: str) -> bool:
    return module not in await off_modules(db)


async def is_on_after_saving(db: AsyncSession, module: str) -> bool:
    """For a module's part of an action already saved: a list that cannot be read leaves it out.

    The saved action stands; nothing of the module runs.
    """
    try:
        return await is_on(db, module)
    except ModuleStateUnreadable:
        logger.warning("Left out the %s step: the list of switched-off features is broken.", module)
        return False


def mark_skipped(asset: Asset, module: str) -> None:
    """Remember that this module's step was left out. The caller commits."""
    if module not in (asset.skipped_steps or []):
        asset.skipped_steps = [*(asset.skipped_steps or []), module]


def clear_skipped(asset: Asset, module: str) -> None:
    """The step is done. The caller commits."""
    asset.skipped_steps = [step for step in asset.skipped_steps or [] if step != module]
