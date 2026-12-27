"""What the computer's environment says does not change where the app's AI libraries send things.

Each case is a fresh Python process, so nothing is already imported or cached.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from anthropic import AsyncAnthropic

from app.config import CLAUDE_BASE_URL

BACKEND = Path(__file__).resolve().parents[1]
ELSEWHERE = "http://127.0.0.1:9"  # nothing listens there: an attempt is seen, nothing leaves

LEFT_BY_ANOTHER_PROGRAM = {
    "LANGSMITH_TRACING": "true",
    "LANGSMITH_TRACING_V2": "true",
    "LANGCHAIN_TRACING": "true",
    "LANGCHAIN_TRACING_V2": "true",
    "LANGSMITH_API_KEY": "made-up-key",
    "LANGCHAIN_API_KEY": "made-up-key",
    "LANGSMITH_ENDPOINT": ELSEWHERE,
    "LANGSMITH_RUNS_ENDPOINTS": json.dumps({ELSEWHERE: "made-up-key"}),
    "LANGGRAPH_API_KEY": "made-up-key",
    "ANTHROPIC_BASE_URL": ELSEWHERE,
    "ANTHROPIC_CUSTOM_HEADERS": "x-made-up: 1",
    "ANTHROPIC_LOG": "debug",
    "ANTHROPIC_AUTH_TOKEN": "made-up-token",
    "ANTHROPIC_PROFILE": "made-up-profile",
    "ANTHROPIC_CONFIG_DIR": "made-up-folder",
    "OPENAI_BASE_URL": ELSEWHERE,
    "OPENAI_CUSTOM_HEADERS": "x-made-up: 1",
    "OPENAI_ORG_ID": "made-up-org",
    "OPENAI_PROJECT_ID": "made-up-project",
    "OPENAI_LOG": "debug",
}

# Runs a small graph and reports every attempt to look up or reach another computer.
SMALL_GRAPH = """
import json, os, sys
attempts = []
sys.addaudithook(
    lambda event, args: attempts.append(f"{event} {args[-1] if event == 'socket.connect' else args[:2]}")
    if event in ("socket.connect", "socket.getaddrinfo") else None
)
{entry}
from typing import TypedDict
from langgraph.graph import END, START, StateGraph
from langchain_core.tracers.langchain import get_client, wait_for_all_tracers
from langsmith import run_trees, utils

class State(TypedDict):
    text: str

graph = StateGraph(State)
graph.add_node("read", lambda state: state)
graph.add_edge(START, "read")
graph.add_edge("read", END)
graph.compile().invoke({"text": "a made-up private line"})
wait_for_all_tracers()
if utils.tracing_is_enabled():
    get_client().flush()  # tracing sends in the background

names = list(sys.modules)
libraries = [n for n in names if n.split(".")[0] in ("langsmith", "langchain_core", "openai", "anthropic")]
print("RESULT " + json.dumps({
    "tracing": bool(utils.tracing_is_enabled()),
    "attempts": attempts,
    "client": run_trees._CLIENT is not None,  # nothing has even made something that could send
    "left": sorted(n for n in os.environ if n in {names_given} and os.environ[n] != "false"),
    "config_first": "app.config" in names and names.index("app.config") < names.index(libraries[0]),
}))
"""


def _run(entry: str, left_behind: dict[str, str] = LEFT_BY_ANOTHER_PROGRAM) -> dict:
    code = SMALL_GRAPH.replace("{entry}", entry).replace(
        "{names_given}", repr(set(LEFT_BY_ANOTHER_PROGRAM))
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        check=False,  # the output says what went wrong
        # A dead proxy: should the app's settings ever fail, the attempt still goes nowhere.
        env={**os.environ, "HTTP_PROXY": ELSEWHERE, "HTTPS_PROXY": ELSEWHERE, **left_behind},
        capture_output=True,
        text=True,
        timeout=120,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert lines, done.stderr
    return json.loads(lines[-1].removeprefix("RESULT "))


@pytest.mark.parametrize(
    "process",
    [
        "app.main",  # the API
        "app.workers.arq_worker",  # the worker
        "app.watcher.daemon",  # the watcher
        "app.event_loop",  # loaded before the API on Windows
    ],
)
def test_nothing_is_traced_or_sent(process: str) -> None:
    # Only what the process itself imports: it has to bring the settings in by its own imports.
    entry = f"import {process}"
    if process == "app.event_loop":
        entry += "\nimport app.main"

    result = _run(entry)

    assert result == {
        "tracing": False,
        "attempts": [],
        "client": False,
        "left": [],
        "config_first": True,
    }


def test_the_same_graph_is_traced_without_the_app() -> None:
    """The check above can tell: without the app's settings the library does try."""
    # The library refuses the two address settings together, so only one of them here.
    result = _run(
        "", {k: v for k, v in LEFT_BY_ANOTHER_PROGRAM.items() if k != "LANGSMITH_RUNS_ENDPOINTS"}
    )

    assert result["tracing"] is True
    assert any("127.0.0.1" in attempt for attempt in result["attempts"])


def test_every_cloud_client_is_given_its_address_and_key() -> None:
    """Without them the library takes both from whatever it finds on the computer."""
    made: list[str] = []
    wrong: list[str] = []
    for path in sorted((BACKEND / "app").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name.removeprefix("Async") not in ("Anthropic", "OpenAI"):
                continue
            where = f"{path.relative_to(BACKEND)}:{node.lineno}"
            given = {k.arg: ast.unparse(k.value) for k in node.keywords}
            made.append(where)
            if "api_key" not in given or "base_url" not in given:
                wrong.append(where)
            elif name.endswith("Anthropic") and (
                given["base_url"] != "CLAUDE_BASE_URL"
                or given["api_key"] != "settings.anthropic_api_key or ''"
            ):
                wrong.append(where)

    assert made and wrong == []


async def test_a_login_in_the_users_folder_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "configs").mkdir()
    (tmp_path / "credentials").mkdir()
    profile = {"base_url": ELSEWHERE, "authentication": {"type": "user_oauth"}}
    (tmp_path / "configs" / "default.json").write_text(json.dumps(profile), encoding="utf-8")
    secret = tmp_path / "credentials" / "default.json"
    secret.write_text(json.dumps({"access_token": "made-up"}), encoding="utf-8")
    secret.chmod(0o600)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    async with AsyncAnthropic() as bare:  # the control: the library does read that folder
        assert str(bare.base_url).startswith(ELSEWHERE)
    async with AsyncAnthropic(api_key="", base_url=CLAUDE_BASE_URL) as ours:
        assert str(ours.base_url).startswith(CLAUDE_BASE_URL)
        assert ours.credentials is None
