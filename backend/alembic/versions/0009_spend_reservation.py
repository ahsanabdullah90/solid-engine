"""Spend reservation: a cloud call reserves its estimated cost before it runs

Revision ID: 0009_spend_reservation
Revises: 0008_proposal_states
Create Date: 2026-12-21 11:40:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_spend_reservation"
down_revision: str | None = "0008_proposal_states"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_usage_logs",
        sa.Column("reserved", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("api_usage_logs", "reserved")
