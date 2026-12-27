"""A missing file remembers its earlier status, so it gets it back when it returns

Revision ID: 0011_status_before_missing
Revises: 0010_usage_monthly
Create Date: 2026-12-27 06:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_status_before_missing"
down_revision: str | None = "0010_usage_monthly"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column(
            "status_before_missing",
            postgresql.ENUM(name="assetstatus", create_type=False),  # the type already exists
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("assets", "status_before_missing")
