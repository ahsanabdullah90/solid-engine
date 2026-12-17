"""Offline guard: every ORM table must be created by an Alembic migration."""

from __future__ import annotations

import re
from pathlib import Path

import app.db.models_cloud
import app.db.models_expiry
import app.db.models_incidents
import app.db.models_rules
import app.db.models_system
import app.db.models_vault  # noqa: F401
from app.db.models import Base

VERSIONS_DIR = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def test_every_model_table_has_a_migration() -> None:
    source = "\n".join(p.read_text(encoding="utf-8") for p in VERSIONS_DIR.glob("*.py"))
    created = set(re.findall(r"op\.create_table\(\s*['\"](\w+)['\"]", source))
    missing = set(Base.metadata.tables) - created
    assert not missing, f"Add an Alembic migration for: {sorted(missing)}"


def test_cloud_send_migration_follows_workload_control() -> None:
    source = (VERSIONS_DIR / "0007_cloud_send_proposal.py").read_text(encoding="utf-8")
    assert 'down_revision: str | None = "0006_workload_control"' in source
    assert "ADD VALUE IF NOT EXISTS 'CLOUD_SEND'" in source
