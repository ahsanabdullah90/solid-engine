"""A project's folder and name templates

Revision ID: 0026_name_templates
Revises: 0025_conversations
Create Date: 2026-12-30 16:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0026_name_templates"
down_revision: str | None = "0025_conversations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("folder_template", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("name_template", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "name_template")
    op.drop_column("projects", "folder_template")
