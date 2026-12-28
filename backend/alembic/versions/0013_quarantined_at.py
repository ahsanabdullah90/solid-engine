"""A quarantined file keeps the date it was set aside, the clock for the purge

Revision ID: 0013_quarantined_at
Revises: 0012_skipped_steps
Create Date: 2026-12-27 21:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_quarantined_at"
down_revision: str | None = "0012_skipped_steps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The date of the audit entry that put the file where it is, or else the row's change time, which
# was the clock until now.
BACKFILL = """
UPDATE assets SET quarantined_at = COALESCE(
    (SELECT max(a.created_at) FROM audit_logs a
     WHERE a.dest_path = assets.full_path AND a.reverted_at IS NULL
       AND a.action_type IN ('QUARANTINE', 'CLOUD_SAFE_OFFLOAD')),
    assets.updated_at
)
WHERE assets.status = 'QUARANTINED'
"""


def upgrade() -> None:
    op.add_column("assets", sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_column("assets", "quarantined_at")
