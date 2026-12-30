"""A project may have its own, higher limit for filing without asking

Revision ID: 0029_project_limits
Revises: 0028_intake_folder
Create Date: 2026-12-30 20:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_project_limits"
down_revision: str | None = "0028_intake_folder"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("auto_limit", sa.Float()))
    op.add_column("projects", sa.Column("auto_limit_declined", sa.Integer()))
    op.create_check_constraint(
        "ck_projects_auto_limit", "projects", "auto_limit BETWEEN 0.85 AND 1.0"
    )


def downgrade() -> None:
    op.drop_constraint("ck_projects_auto_limit", "projects", type_="check")
    op.drop_column("projects", "auto_limit_declined")
    op.drop_column("projects", "auto_limit")
