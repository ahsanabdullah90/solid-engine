"""Monthly totals of cloud usage: old single rows are summarised here by the nightly cleanup

Revision ID: 0010_usage_monthly
Revises: 0009_spend_reservation
Create Date: 2026-12-26 22:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_usage_monthly"
down_revision: str | None = "0009_spend_reservation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_usage_monthly",
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("month", "provider", "model"),
    )


def downgrade() -> None:
    op.drop_table("api_usage_monthly")
