"""Workload control: work level per watched folder and per file

Revision ID: 0006_workload_control
Revises: 0005_embedding_model
Create Date: 2026-12-13 18:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_workload_control"
down_revision: str | None = "0005_embedding_model"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing folders keep doing what they did: full work.
    op.add_column(
        "watched_roots",
        sa.Column("processing_level", sa.String(length=8), nullable=False, server_default="full"),
    )
    op.add_column(
        "watched_roots",
        sa.Column(
            "folder_levels",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column("assets", sa.Column("work_level", sa.String(length=8), nullable=True))


def downgrade() -> None:
    op.drop_column("assets", "work_level")
    op.drop_column("watched_roots", "folder_levels")
    op.drop_column("watched_roots", "processing_level")
