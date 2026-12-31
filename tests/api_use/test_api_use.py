"""Tests for the API-use tool: calls followed to screens, nothing changed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.api_use import __main__ as cli

CLIENT = b"""export interface Item {
  id: string;
}

export const api = {
  listItems: () => request<Item[]>("/api/items"),
  createItem: (name: string) =>
    request<Item>("/api/items", { method: "POST", body: JSON.stringify({ name }) }),
  latest: () => request<Item>("/api/items/latest"),
  item: (id: string, full = false) =>
    request<Item>(`/api/items/${encodeURIComponent(id)}${full ? "?full=true" : ""}`),
  deleteItem: (id: string) => request<void>(`/api/items/${id}`, { method: "DELETE" }),
  health: () => request<Health>("/api/health"),
  gone: () => request<void>("/api/gone", { method: "PUT" }),
};
"""

QUERIES = b"""import { api } from "./client";

export const healthQuery = queryOptions({ queryFn: () => api.health() });
export const latestQuery = queryOptions({ queryFn: () => api.latest() });
"""

ITEMS_PAGE = b"""import { api } from "../api/client";
import { healthQuery } from "../api/queries";

const list = useQuery({ queryFn: api.listItems });
const health = useQuery(healthQuery);
const remove = () => api.deleteItem("a");
// api.createItem is not used here, and neither is "/api/unused".
const preview = <img src={`/api/items/${id}/preview`} />;
"""

MOVE_PART = b"""import { api } from "../api/client";

const answer = (path: string) => fetch(`/api/move/${path}`, { method: "POST" });
const open = () => api.item("a");
const old = () => fetch("/api/old");
"""


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    paths = {
        "/api/health": {"get": {}},
        "/api/items": {"get": {}, "post": {}},
        "/api/items/latest": {"get": {}},
        "/api/items/{item_id}": {"get": {}, "delete": {}, "parameters": []},
        "/api/items/{item_id}/preview": {"get": {}},
        "/api/move/accept": {"post": {}},
        "/api/move/cancel": {"post": {}},
        "/api/move/check": {"get": {}},
        "/api/unused": {"get": {}},
    }
    _write(tmp_path / "backend" / "openapi.json", json.dumps({"paths": paths}).encode())
    src = tmp_path / "frontend" / "src"
    _write(src / "api" / "client.ts", CLIENT)
    _write(src / "api" / "queries.ts", QUERIES)
    _write(src / "api" / "schema.d.ts", b'export interface paths {\n  "/api/unused": {};\n}\n')
    _write(src / "pages" / "Items.tsx", ITEMS_PAGE)
    _write(src / "components" / "Move.tsx", MOVE_PART)
    _write(src / "__tests__" / "a.test.tsx", b'api.createItem("a");\nfetch("/api/unused");\n')
    return tmp_path


def test_prints_who_uses_each_call_and_changes_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _snapshot(repo)

    assert cli.main(["--repo", str(repo)]) == 0

    lines = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert lines == [
        "API calls that screens use (7):",
        "GET /api/health pages/Items.tsx",
        "GET /api/items pages/Items.tsx",
        "DELETE /api/items/{item_id} pages/Items.tsx",
        "GET /api/items/{item_id} components/Move.tsx",
        "GET /api/items/{item_id}/preview pages/Items.tsx",
        "POST /api/move/accept components/Move.tsx (?)",
        "POST /api/move/cancel components/Move.tsx (?)",
        "(?) = part of the address is filled in while the app runs, so this use is a guess.",
        "",
        "API calls that no screen uses (4):",
        "POST /api/items",
        "GET /api/items/latest",
        "GET /api/move/check",
        "GET /api/unused",
        "",
        "Calls in screens that the API does not have (2):",
        "PUT /api/gone only api/client.ts (no screen uses it)",
        "GET /api/old components/Move.tsx",
    ]
    assert _snapshot(repo) == before


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("/api/items", "/api/items"),
        ("/api/items/{}", "/api/items/{}"),
        ("/api/items/{}{}", "/api/items/{}"),
        ("/api/drives{}", "/api/drives"),
        ("/api/items/{}/preview{}", "/api/items/{}/preview"),
        ("/api/search?q={}", "/api/search"),
        ("/api/{}/export?{}", "/api/{}/export"),
    ],
)
def test_clean_path_keeps_the_path_and_drops_the_query(address: str, expected: str) -> None:
    assert cli._clean_path(address) == expected


def test_reads_the_method_of_each_call_and_no_other() -> None:
    text = (
        "const a = () =>\n"
        "  request<Row[]>(\n"
        '    `/api/cloud?name=${encodeURIComponent(n)}${s ? `&state=${s}` : ""}`\n'
        "  );\n"
        "const b = () =>\n"
        '  request<void>("/api/load", {\n'
        "    body: JSON.stringify({ name }),\n"
        '    method: "POST",\n'
        "  });\n"
        'const c = `/api/check${refresh ? "?refresh=true" : ""}`;\n'
        'const d = { method: "DELETE" };\n'
    )

    assert [call for _, call in cli._written_calls(text)] == [
        ("GET", "/api/cloud"),
        ("POST", "/api/load"),
        ("GET", "/api/check"),
    ]


def test_an_exact_path_wins_over_one_with_a_variable() -> None:
    api = [("GET", "/api/items/latest"), ("GET", "/api/items/{item_id}")]

    report = cli.compare(api, {("GET", "/api/items/latest"): {"a.tsx"}})

    assert report.used == {("GET", "/api/items/latest"): {"a.tsx": True}}
    assert report.unused == [("GET", "/api/items/{item_id}")]
    assert report.missing == {}


@pytest.mark.parametrize("present", ["nothing", "openapi.json only"])
def test_stops_when_there_is_nothing_to_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], present: str
) -> None:
    if present == "openapi.json only":
        _write(tmp_path / "backend" / "openapi.json", b'{"paths": {}}')

    assert cli.main(["--repo", str(tmp_path)]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("Stopped: ")
