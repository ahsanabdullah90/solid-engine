"""Only the files named here may connect anywhere. A new one is a new way off this PC: before
adding it, say what it sends and where."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# library -> the files of `app/` that may use it
MAY_CONNECT = {
    "anthropic": {"services/cloud_door.py"},
    "openai": {"services/cloud_door.py"},
    "httpx": {
        "modules/chat/rag.py",  # local AI
        "modules/system_check/check.py",
        "services/api_keys.py",  # tests a key: sends only the key
        "services/gpu_jobs.py",
        "services/local_ai.py",
        "services/local_vlm_client.py",
    },
    "urllib.request": {"services/local_runtime.py", "supervisor/parts.py"},
    "huggingface_hub": {
        "services/embeddings.py",
        "services/model_store.py",
        "services/transcription.py",
    },
    "http.client": {"services/local_runtime.py"},
    "socket": {"services/local_runtime.py", "services/local_setup.py", "supervisor/servers.py"},
    "urllib3": set(),
    "httpx2": set(),
    "websockets": set(),
    "requests": set(),
    "aiohttp": set(),
    "smtplib": set(),
    "ftplib": set(),
}


def _imported(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _users(library: str) -> set[str]:
    return {
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if any(
            name == library or name.startswith(f"{library}.")
            for name in _imported(ast.parse(path.read_text(encoding="utf-8")))
        )
    }


def test_only_the_named_files_connect() -> None:
    assert {library: _users(library) for library in MAY_CONNECT} == MAY_CONNECT


# The files that may say "this may leave this PC": each one applies the gate's rules first.
MAY_ANSWER_FOR_THE_GATE = {
    "modules/chat/rag.py",
    "modules/duplicates/compare.py",
    "modules/expiry_dates/tracker.py",
    "modules/sorting/nodes.py",
    "modules/timeline/timeline.py",
}


def test_only_the_named_files_answer_for_the_privacy_gate() -> None:
    builds = {
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if any(
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", None)) == "GateAnswer"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    }
    assert builds == MAY_ANSWER_FOR_THE_GATE


# What sends files off this PC -> the only files that may call it. Each caller writes the record.
MAY_SEND_FILES = {
    "copy_file": {"modules/cloud_storage/cloud_reconciliation.py"},
    "upload_and_verify_via_rclone": {"modules/cloud_storage/routes_cloud.py"},
    "backup": {"modules/backups/runner.py"},  # restic.backup
    "run_restic_backup": {"modules/backups/runner.py"},
}


def test_only_the_named_files_send_files() -> None:
    used: dict[str, set[str]] = {name: set() for name in MAY_SEND_FILES}
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "backup":
                if getattr(node.value, "id", None) == "restic":
                    used["backup"].add(path.relative_to(APP).as_posix())
                continue
            if isinstance(node, ast.ImportFrom):
                names = [alias.name for alias in node.names]
            else:
                names = [getattr(node, "id", None) or getattr(node, "attr", None)]
            for name in names:
                if name in used and name != "backup":
                    used[name].add(path.relative_to(APP).as_posix())
    assert used == MAY_SEND_FILES
