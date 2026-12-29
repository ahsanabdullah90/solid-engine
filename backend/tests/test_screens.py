"""The API serves the built screens, and nothing else through them."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request

from app.main import app as real_app
from app.screens import PUBLIC_FILES, page_headers, screen_routes

SECRET = "the password"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    (tmp_path / ".env").write_text(SECRET, encoding="utf-8")
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<title>Solid Engine</title> one", encoding="utf-8")
    (folder / "assets" / "index-abc123.js").write_text("let a = 1;", encoding="utf-8")
    (folder / "assets" / "index-abc123.css").write_text("a {}", encoding="utf-8")
    (folder / "logo.ico").write_bytes(b"icon")
    (folder / "notes.txt").write_text("not one of the three", encoding="utf-8")
    return folder


def _client(dist: Path) -> TestClient:
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/real")
    def real() -> dict[str, bool]:
        return {"ok": True}

    app.router.routes.extend(screen_routes(dist))
    return TestClient(app, base_url="http://localhost")


def test_the_page_and_its_files_are_served_with_their_types(dist: Path) -> None:
    client = _client(dist)

    page = client.get("/")
    assert page.status_code == 200 and "Solid Engine" in page.text
    assert page.headers["content-type"].startswith("text/html")
    assert page.headers["cache-control"] == "no-cache"
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["x-content-type-options"] == "nosniff"
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "object-src 'none'" in policy
    assert "unsafe-" not in policy and "http" not in policy  # nothing inline, no other site
    assert "connect-src 'self' ws://localhost" in policy
    script = client.get("/assets/index-abc123.js")
    assert script.headers["content-type"].startswith("text/javascript")
    assert "immutable" in script.headers["cache-control"]
    assert client.get("/assets/index-abc123.css").headers["content-type"].startswith("text/css")
    assert client.get("/logo.ico").content == b"icon"
    assert client.head("/").status_code == 200


@pytest.mark.parametrize(
    "host, socket",
    [
        ("localhost:8000", " ws://localhost:8000"),
        ("127.0.0.1:8123", " ws://127.0.0.1:8123"),
        ("localhost:80; script-src *", ""),  # passes the host check, must not reach the header
    ],
)
def test_only_the_apps_own_address_goes_into_the_policy(host: str, socket: str) -> None:
    request = Request({"type": "http", "headers": [(b"host", host.encode())]})

    assert page_headers(request)["Content-Security-Policy"].endswith(f"connect-src 'self'{socket}")


def test_an_update_shows_the_new_page_and_drops_the_old_files(dist: Path) -> None:
    client = _client(dist)
    assert "one" in client.get("/").text

    (dist / "index.html").write_text("<title>Solid Engine</title> two", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").rename(dist / "assets" / "index-new999.js")

    assert "two" in client.get("/").text
    old = client.get("/assets/index-abc123.js")
    assert old.status_code == 404 and old.headers["cache-control"] == "no-cache"
    assert client.get("/assets/index-new999.js").status_code == 200


@pytest.mark.parametrize(
    "address",
    [
        "/../.env",
        "/%2e%2e/.env",
        "/..%2f.env",
        "/assets/../../.env",
        "/assets/%2e%2e%2f%2e%2e%2f.env",
        "/assets/..%5c..%5c.env",
        "/assets/%5c%5cserver%5cshare%5cfile",
        "/assets/%2e%2e",
        "/assets/C:%5cWindows%5cwin.ini",
        "/notes.txt",
        "/assets/missing.js",
    ],
)
def test_nothing_outside_the_screens_is_served(dist: Path, address: str) -> None:
    answer = _client(dist).get(address)

    assert answer.status_code == 404
    assert SECRET not in answer.text


@pytest.mark.parametrize("address", ["/api", "/api/nothing", "/ws", "/ws/events", "/inbox"])
def test_the_page_answers_no_other_address(dist: Path, address: str) -> None:
    answer = _client(dist).get(address)

    assert answer.status_code == 404
    assert "Solid Engine" not in answer.text


def test_a_missing_build_says_so(tmp_path: Path) -> None:
    client = _client(tmp_path / "dist")

    page = client.get("/")
    assert page.status_code == 503
    assert "The screens are not built yet" in page.text and "npm run build" in page.text
    assert client.get("/assets/index-abc123.js").status_code == 404
    assert client.get("/logo.ico").status_code == 404
    assert client.get("/api/real").json() == {"ok": True}


def test_another_host_name_gets_nothing(dist: Path) -> None:
    client = _client(dist)

    assert client.get("/", headers={"host": "rebound.example"}).status_code == 400


def test_the_app_serves_the_screen_after_every_other_address() -> None:
    paths = [getattr(route, "path", "") for route in real_app.router.routes]

    assert paths.index("/assets/{name}") > paths.index("/") > 0
    assert paths[-len(PUBLIC_FILES) :] == [f"/{name}" for name in PUBLIC_FILES]


def test_the_public_files_are_the_ones_the_screen_has() -> None:
    public = Path(__file__).resolve().parents[2] / "frontend" / "public"

    assert sorted(PUBLIC_FILES) == sorted(p.name for p in public.iterdir() if p.is_file())
    # The fonts' licence texts go into the build beside them; no page asks for them.
    assert [p.name for p in public.iterdir() if p.is_dir()] == ["licenses"]
