"""assets.text_source: how a file's text was read, and which scans wait for a reader

Revision ID: 0003_text_source
Revises: 0002_system_views
Create Date: 2026-12-12 14:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_text_source"
down_revision: str | None = "0002_system_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("text_source", sa.String(length=32), nullable=True))
    op.create_index("ix_assets_text_source", "assets", ["text_source"], unique=False)
    # Photos and scans indexed before this were never read: queue them for the reader job.
    op.execute(
        """
        UPDATE assets SET text_source = 'waiting_ocr'
        WHERE text_source IS NULL
          AND (
            lower(ext) IN ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tiff', '.tif')
            OR (lower(ext) = '.pdf' AND length(trim(coalesce(extracted_text_preview, ''))) < 80)
          )
        """
    )


def downgrade() -> None:
    op.drop_index("ix_assets_text_source", table_name="assets")
    op.drop_column("assets", "text_source")
