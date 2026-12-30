"""Suggested rules are checked before they can be switched on; a suggestion names its rule

Revision ID: 0027_rule_suggestions
Revises: 0026_name_templates
Create Date: 2026-12-30 17:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0027_rule_suggestions"
down_revision: str | None = "0026_name_templates"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("smart_rules", sa.Column("dismissed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "smart_rules",
        sa.Column("check_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("smart_rules", sa.Column("checked_at", sa.DateTime(timezone=True)))
    op.add_column("smart_rules", sa.Column("matched_files", sa.Integer()))
    op.add_column("smart_rules", sa.Column("filed_there", sa.Integer()))
    op.add_column("suggestions", sa.Column("rule_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_suggestions_rule",
        "suggestions",
        "smart_rules",
        ["rule_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_suggestions_rule", "suggestions", type_="foreignkey")
    op.drop_column("suggestions", "rule_id")
    for column in ("filed_there", "matched_files", "checked_at", "check_pending", "dismissed_at"):
        op.drop_column("smart_rules", column)
