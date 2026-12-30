"""A watched folder can be an intake folder

Revision ID: 0028_intake_folder
Revises: 0027_rule_suggestions
Create Date: 2026-12-30 20:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0028_intake_folder"
down_revision: str | None = "0027_rule_suggestions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "watched_roots",
        sa.Column("is_intake", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("watched_roots", "is_intake")
