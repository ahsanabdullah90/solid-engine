"""Private text goes to "local AI" without further checks, so it must never leave this computer."""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config import REPO_ROOT, Settings, is_this_computer, runs_in_the_cloud, settings
from app.module_registry import fill_links
from app.modules.chat import rag
from app.modules.system_check import check
from app.services import gpu_jobs, local_ai, local_vlm_client


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:11434/",
        "http://[::1]:11434",
        "https://LOCALHOST",
    ],
)
def test_an_address_of_this_computer_is_accepted(url: str) -> None:
    assert is_this_computer(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.5:11434",
        "http://ollama.example.com",
        "http://localhost.example.com:11434",
        "http://127.0.0.1@example.com",
        "http://example.com\\@localhost",
        "http://0.0.0.0:11434",
        "ftp://localhost",
        "localhost:11434",
        "http://localhost?@example.com",
        "http://localhost#@example.com",
        "http://local host",
        "",
    ],
)
def test_any_other_address_is_refused(url: str) -> None:
    assert not is_this_computer(url)
    refused = Settings(_env_file=None, ollama_base_url=url)
    assert refused.ollama_base_url == "" and refused.local_ai_refused


def test_the_settings_load_with_the_few_packages_a_build_script_has() -> None:
    """The database library build loads them with only pydantic-settings and SQLAlchemy."""
    code = "import sys; sys.modules['httpx'] = None; import app.config"
    subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT / "backend", check=True, timeout=60)


def test_a_cloud_model_name_turns_local_ai_off() -> None:
    assert runs_in_the_cloud("gpt-oss:120b-cloud") and runs_in_the_cloud("gemma4:cloud")
    assert not runs_in_the_cloud("qwen2.5:3b") and not runs_in_the_cloud("cloudy")
    for field in ("local_vlm_model", "local_text_model"):
        refused = Settings(_env_file=None, **{field: "gemma4:cloud"})
        assert refused.ollama_base_url == "" and "cloud" in refused.local_ai_refused
    assert Settings(_env_file=None).local_ai_refused == ""


@pytest.fixture(autouse=True)
def _links() -> None:
    fill_links()


@pytest.fixture
def proxy() -> Iterator[tuple[str, list[str]]]:
    """A stand-in for a proxy set on the computer; it records what it is sent."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(502)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()


async def test_no_call_to_local_ai_goes_through_a_proxy(
    proxy: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, seen = proxy
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "ollama_base_url", "http://127.0.0.1:9")  # nothing listens
    monkeypatch.setattr(settings, "enable_local_gpu", True)

    assert not await local_ai.local_ai_ready("qwen2.5:3b", use_cache=False)
    assert not local_ai.ollama_reachable()
    assert not local_ai.model_downloaded("qwen2.5:3b")
    await local_vlm_client.classify_locally_with_vlm(
        filename="a.txt", full_path="a.txt", preview="x", candidates=[], model="m"
    )
    await local_vlm_client.compare_locally(file_a={}, file_b={}, model="m")
    await local_vlm_client.extract_expiry_locally(system="s", payload={}, model="m")
    await gpu_jobs.get_vlm_status()
    for action in (gpu_jobs.evict_vlm, gpu_jobs.load_vlm):
        with contextlib.suppress(Exception):
            await action()
    await check._ollama_state("qwen2.5:3b")
    with contextlib.suppress(Exception):
        await rag._post_local_chat({"model": "m"})
    with contextlib.suppress(Exception):
        local_ai.pull_model("m", lambda _step: None)

    assert seen == []


async def test_a_refused_address_is_said_in_plain_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "local_ai_refused", "OLLAMA_BASE_URL is not this computer")
    monkeypatch.setattr(settings, "ollama_base_url", "")

    assert "not this computer" in (await gpu_jobs.get_vlm_status())["error"]
    with pytest.raises(RuntimeError, match="Local AI is off"):
        local_ai.pull_model("m", lambda _step: None)
    with pytest.raises(RuntimeError, match="Local AI is off"):
        local_ai.start_ollama()
    profile = await check.detect_profile()
    recs = {rec["id"]: rec for rec in check.build_recommendations(profile)}
    assert "not this computer" in recs["local_ai_refused"]["detail"]


@pytest.fixture
def ollama() -> Iterator[tuple[str, list[dict[str, str]]]]:
    """A stand-in for Ollama whose model list the test sets."""
    models: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"models": models}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", models
    finally:
        server.shutdown()


@pytest.mark.parametrize("mark", ["remote_host", "remote_model"])
async def test_a_cloud_model_under_an_ordinary_name_is_not_ready(
    mark: str, ollama: tuple[str, list[dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, models = ollama
    monkeypatch.setattr(settings, "ollama_base_url", url)
    monkeypatch.setattr(local_ai, "_cloud_copies", set())
    model = local_ai.current_model_sync()
    models.append({"name": model})
    assert await local_ai.local_ai_ready(model, use_cache=False)
    assert local_ai.model_downloaded(model) and local_ai.refused_reason(model) == ""

    models[0][mark] = "somewhere else"
    assert not await local_ai.local_ai_ready(model, use_cache=False)
    assert not local_ai.model_downloaded(model)
    assert await check._ollama_state(model) == (True, False)
    assert local_ai.refused_reason(model) == local_ai.CLOUD_COPY
    assert "copy" in (await gpu_jobs.get_vlm_status())["error"]
    with pytest.raises(gpu_jobs.GpuActionError, match="copy"):
        monkeypatch.setattr(settings, "enable_local_gpu", True)
        await gpu_jobs.load_vlm()
    profile = await check.detect_profile()
    recs = {rec["id"]: rec for rec in check.build_recommendations(profile)}
    assert "Remove that model" in recs["local_ai_refused"]["detail"]
