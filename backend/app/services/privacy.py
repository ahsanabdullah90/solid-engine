from __future__ import annotations

import re
import uuid
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

SENSITIVE_PATTERNS = re.compile(
    r"(passport|cnic|nadra|ssn|social.?security|iban|routing.?number|bank.?statement|"
    r"tax.?return|medical|prescription|lab.?report|password|recovery.?key|private.?key)",
    re.IGNORECASE,
)


def is_text_sensitive(text: str) -> bool:
    """True if any sensitive keyword appears anywhere in the text (no length limit)."""
    return bool(SENSITIVE_PATTERNS.search(text))


def cloud_filename(name: str) -> str:
    """File name only, for cloud payloads: folders and the user's name are removed."""
    base = Path(name.replace("\\", "/")).name
    user = Path.home().name
    if user and len(user) >= 3:
        base = re.sub(re.escape(user), "[user]", base, flags=re.IGNORECASE)
    return base


async def linked_to_private_category(db: AsyncSession, asset_id: uuid.UUID) -> bool:
    """True if the asset is linked to a sensitive category, or to a child of one, and the setting is on."""
    from app.db.models import AssetLink, Category, LinkTargetType
    from app.services.runtime_settings import get_runtime_value

    if not await get_runtime_value(db, "private_categories_stay_local"):
        return False
    parent = aliased(Category)
    stmt = (
        select(AssetLink.id)
        .join(Category, Category.id == AssetLink.target_id)
        .outerjoin(parent, parent.id == Category.parent_id)
        .where(
            AssetLink.asset_id == asset_id,
            AssetLink.target_type == LinkTargetType.CATEGORY,
            or_(Category.is_sensitive.is_(True), parent.is_sensitive.is_(True)),
        )
        .limit(1)
    )
    return (await db.scalar(stmt)) is not None


def is_private_content(
    local_only: bool,
    text: str,
    category_sensitive: bool = False,
    private_categories_stay_local: bool = True,
) -> bool:
    """Single rule for whether a file must stay on this computer."""
    if local_only:
        return True
    if is_text_sensitive(text):
        return True
    return bool(category_sensitive and private_categories_stay_local)
