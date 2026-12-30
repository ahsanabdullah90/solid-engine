"""A photo's date, camera and place

Revision ID: 0024_photo_facts
Revises: 0023_saved_searches
Create Date: 2026-12-30 12:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0024_photo_facts"
down_revision: str | None = "0023_saved_searches"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("photo_facts", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("assets", "photo_facts")
