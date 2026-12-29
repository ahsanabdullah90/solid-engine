"""Where the app's files live is decided in one place (app/paths.py)."""

from __future__ import annotations

from pathlib import Path

from app import paths
from app.config import REPO_ROOT, Settings, settings
from app.services import local_runtime, local_setup, secret_store

CLONE = Path(__file__).resolve().parents[2]


def test_a_clone_keeps_every_file_where_it_was() -> None:
    assert paths.PROGRAM_DIR == paths.DATA_HOME == REPO_ROOT == CLONE
    assert secret_store.SECRETS_DIR == CLONE / "backend" / ".solid_cache" / "secrets"
    # (the tests point the crash log elsewhere, so the module's own answer is asked)
    assert paths.CRASH_LOG == CLONE / "backend" / ".solid_cache" / "logs" / "crash_report.jsonl"
    assert local_runtime.RUNTIME_DIR == CLONE / ".solid_runtime"
    assert local_setup.ENV_FILE == CLONE / ".env"
    assert local_setup.LOG_DIR == CLONE / ".solid_logs"
    assert settings.model_config["env_file"] == str(CLONE / ".env")
    assert Settings.model_fields["models_dir"].default == str(CLONE / ".solid_models")
    assert Settings.model_fields["thumbnail_cache_dir"].default == str(
        CLONE / ".solid_cache" / "thumbnails"
    )


def test_nothing_else_works_out_a_place_from_where_its_own_file_is() -> None:
    app = CLONE / "backend" / "app"
    others = [
        source.relative_to(app).as_posix()
        for source in app.rglob("*.py")
        if source.name != "paths.py" and "__file__" in source.read_text(encoding="utf-8")
    ]
    assert others == []
