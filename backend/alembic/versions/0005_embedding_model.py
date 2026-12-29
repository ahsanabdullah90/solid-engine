"""Record which model made each search vector (assets and chunks)

Revision ID: 0005_embedding_model
Revises: 0004_queue_transcripts
Create Date: 2026-12-13 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_embedding_model"
down_revision: str | None = "0004_queue_transcripts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("embedding_model", sa.String(length=64), nullable=True))
    op.create_index("ix_assets_embedding_model", "assets", ["embedding_model"], unique=False)
    op.add_column(
        "asset_chunks", sa.Column("embedding_model", sa.String(length=64), nullable=True)
    )
    # Until now only BGE-M3 made vectors.
    op.execute("UPDATE assets SET embedding_model = 'BAAI/bge-m3' WHERE embedding IS NOT NULL")
    op.execute(
        "UPDATE asset_chunks SET embedding_model = 'BAAI/bge-m3' WHERE embedding IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("asset_chunks", "embedding_model")
    op.drop_index("ix_assets_embedding_model", table_name="assets")
    op.drop_column("assets", "embedding_model")
