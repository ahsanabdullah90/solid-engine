"""A file remembers the steps left out while a module was switched off

Revision ID: 0012_skipped_steps
Revises: 0011_status_before_missing
Create Date: 2026-12-27 17:40:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_skipped_steps"
down_revision: str | None = "0011_status_before_missing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column("skipped_steps", postgresql.JSONB(), server_default="[]", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("assets", "skipped_steps")
