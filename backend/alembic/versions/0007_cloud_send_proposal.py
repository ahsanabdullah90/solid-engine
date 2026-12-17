"""Cloud-send proposals: new action type CLOUD_SEND (asks before a file goes to the cloud)

Revision ID: 0007_cloud_send_proposal
Revises: 0006_workload_control
Create Date: 2026-12-17 09:20:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_cloud_send_proposal"
down_revision: str | None = "0006_workload_control"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE proposalactiontype ADD VALUE IF NOT EXISTS 'CLOUD_SEND'")


def downgrade() -> None:
    # PostgreSQL cannot remove an enum value. Existing CLOUD_SEND rows are kept, and an
    # older app simply never reads them, so this downgrade does nothing.
    pass
