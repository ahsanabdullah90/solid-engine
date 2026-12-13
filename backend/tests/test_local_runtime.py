"""Docker-free setup: event loop choice and which database tools get used (no services needed)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from app.config import settings
from app.event_loop import loop_supports_psycopg, new_event_loop
from app.services import local_runtime


def test_server_loop_factory_works_with_psycopg() -> None:
    async def probe() -> bool:
        return loop_supports_psycopg()

    with asyncio.Runner(loop_factory=new_event_loop) as runner:
        assert runner.run(probe()) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only default loop")
def test_windows_default_loop_is_detected_as_unsupported() -> None:
    async def probe() -> bool:
        return loop_supports_psycopg()

    with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
        assert runner.run(probe()) is False


def test_worker_import_selects_a_psycopg_compatible_loop() -> None:
    import app.workers.arq_worker  # noqa: F401  (sets the policy on import)

    if sys.platform == "win32":
        policy = asyncio.get_event_loop_policy()
        assert isinstance(policy, asyncio.WindowsSelectorEventLoopPolicy)


def test_local_database_uses_bundled_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(local_runtime, "pg_binary", lambda name: f"/bin/{name}")
    monkeypatch.setattr(
        settings, "database_url", "postgresql+asyncpg://me:s3cret@localhost:5544/appdb"
    )
    (tmp_path / "pgdata").mkdir()
    (tmp_path / "pgdata" / "PG_VERSION").write_text("16", encoding="utf-8")

    command = local_runtime.pg_dump_command("me", "appdb", "solid_engine_db")
    assert command is not None
    cmd, env = command
    assert cmd[0] == "/bin/pg_dump" and "5544" in cmd and "s3cret" not in cmd
    assert env is not None and env["PGPASSWORD"] == "s3cret"
    assert local_runtime.pg_restore_list_command("solid_engine_db") == ["/bin/pg_restore", "--list"]


def test_pg_dump_uses_system_binary_without_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(local_runtime, "pg_binary", lambda _name: None)
    monkeypatch.setattr(
        settings, "database_url", "postgresql+asyncpg://me:s3cret@localhost:5544/appdb"
    )
    monkeypatch.setattr(
        local_runtime.shutil, "which", lambda name: f"/usr/bin/{name}" if "pg_" in name else None
    )

    command = local_runtime.pg_dump_command("me", "appdb", "solid_engine_db")
    assert command is not None
    cmd, env = command
    assert cmd[0] == "/usr/bin/pg_dump" and "docker" not in cmd
    assert env is not None and env["PGPASSWORD"] == "s3cret"
    assert local_runtime.pg_restore_list_command("solid_engine_db") == [
        "/usr/bin/pg_restore",
        "--list",
    ]

    monkeypatch.setattr(local_runtime.shutil, "which", lambda _name: None)
    assert local_runtime.pg_dump_command("me", "appdb", "solid_engine_db") is None
    assert local_runtime.pg_restore_list_command("solid_engine_db") is None


async def test_missing_ai_packages_do_not_stop_indexing(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.workers.gpu_service import gpu_manager

    def missing() -> None:
        raise ImportError("sentence_transformers")

    monkeypatch.setattr(gpu_manager, "_get_embedder", missing)
    assert await gpu_manager.embed_texts(["invoice"]) == []


def test_placeholder_api_keys_count_as_not_configured() -> None:
    from app.config import Settings

    cfg = Settings(
        deepseek_api_key="your_deepseek_api_key_here", anthropic_api_key="", _env_file=None
    )
    assert cfg.deepseek_api_key is None and cfg.anthropic_api_key is None
    assert Settings(deepseek_api_key="sk-test", _env_file=None).deepseek_api_key == "sk-test"
