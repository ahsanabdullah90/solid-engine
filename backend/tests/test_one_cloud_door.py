"""Only the files named here may connect anywhere. A new one is a new way off this PC: before
adding it, say what it sends and where."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# library -> the files of `app/` that may use it
MAY_CONNECT = {
    "anthropic": {"services/llm_clients.py"},
    "openai": {"services/llm_clients.py"},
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
        "services/model_pins.py",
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
