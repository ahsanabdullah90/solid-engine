"""The record of what left this PC: one row per send, kept for ever.

The row is written before the send, so a failed or cut one still shows, and completed after it.
It holds file names, never a folder, the content or a question.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Literal

from app.db.models import SentRecord, utcnow
from app.db.session import AsyncSessionLocal
from app.services.privacy import cloud_filename

logger = logging.getLogger("solid_engine.sent_log")

Outcome = Literal["sent", "failed", "not_sent"]


async def start(
    *, service: str, purpose: str, files: Sequence[str] = (), size: int | None = None
) -> uuid.UUID:
    """Write the row before anything leaves. If this fails, the caller must not send."""
    record = SentRecord(
        service=service[:64],
        purpose=purpose,
        file_names=list(dict.fromkeys(cloud_filename(name) for name in files)),
        size_bytes=size,
        outcome="started",
    )
    async with AsyncSessionLocal() as db:
        db.add(record)
        await db.commit()
    return record.id


async def finish(
    record_id: uuid.UUID,
    outcome: Outcome,
    *,
    size: int | None = None,
    cost_usd: float | None = None,
) -> None:
    """Complete the row. A failure here leaves it as "started": the send has happened."""
    try:
        async with AsyncSessionLocal() as db:
            record = await db.get(SentRecord, record_id)
            if record is None:
                return
            record.outcome = outcome
            record.finished_at = utcnow()
            if size is not None:
                record.size_bytes = size
            record.cost_usd = cost_usd
            await db.commit()
    except Exception:
        logger.warning("Could not complete the record of a send.", exc_info=True)
