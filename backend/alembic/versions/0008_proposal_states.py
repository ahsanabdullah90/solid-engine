"""Proposal states: OUT_OF_DATE (the file changed before approval) and EXPIRED (too old, or replaced)

Revision ID: 0008_proposal_states
Revises: 0007_cloud_send_proposal
Create Date: 2026-12-21 07:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_proposal_states"
down_revision: str | None = "0007_cloud_send_proposal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE proposalstatus ADD VALUE IF NOT EXISTS 'OUT_OF_DATE'")
    op.execute("ALTER TYPE proposalstatus ADD VALUE IF NOT EXISTS 'EXPIRED'")


def downgrade() -> None:
    # PostgreSQL cannot remove enum values. Existing rows keep their status; an older app never reads them.
    pass
