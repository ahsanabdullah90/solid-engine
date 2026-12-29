"""Remember which picture a file's stored text was read from

Revision ID: 0014_text_sha256
Revises: 0013_quarantined_at
Create Date: 2026-12-28 21:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014_text_sha256"
down_revision: str | None = "0013_quarantined_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("text_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("assets", "text_sha256")
