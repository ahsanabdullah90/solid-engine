"""One-way Notion mirror for the Solid Engine agent-board branch (stdlib only)."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import board, config, git_ops

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

HttpFn = Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]]


def default_http(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform an HTTP JSON request using urllib.request."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Notion API {method} {url} -> {exc.code}: {body}") from exc


def _rich_text_prop(text: str) -> dict[str, Any]:
    content = text[:2000]
    return {
        "rich_text": [{"type": "text", "text": {"content": content}}] if content else []
    }


def _title_prop(text: str) -> dict[str, Any]:
    return {
        "title": [{"type": "text", "text": {"content": (text or "Untitled")[:2000]}}]
    }


def _select_prop(value: str) -> dict[str, Any]:
    return {"select": {"name": value}}


def _date_prop(iso_str: str | None) -> dict[str, Any]:
    return {"date": {"start": iso_str} if iso_str else None}


def _url_prop(url: str | None) -> dict[str, Any]:
    cleaned = (url or "").strip()
    if cleaned.startswith(("http://", "https://")):
        return {"url": cleaned}
    return {"url": None}


def _extract_rich_text(prop: dict[str, Any] | None) -> str:
    if not prop:
        return ""
    items = prop.get("rich_text") or []
    return "".join(str(item.get("plain_text", "")) for item in items)


def _extract_select(prop: dict[str, Any] | None) -> str:
    if not prop:
        return ""
    sel = prop.get("select")
    if isinstance(sel, dict):
        return str(sel.get("name", ""))
    return ""


def _claim_properties(claim: dict[str, Any]) -> dict[str, Any]:
    agent = str(claim.get("agent", "Other"))
    if agent not in config.ALLOWED_AGENTS:
        agent = "Other"
    areas_str = ", ".join(str(a) for a in claim.get("areas", []))
    taken_over = str(claim.get("takenOverFrom") or "")
    return {
        "Task": _title_prop(str(claim.get("task", ""))),
        "Claim ID": _rich_text_prop(str(claim.get("id", ""))),
        "Agent": _select_prop(agent),
        "Branch": _rich_text_prop(str(claim.get("branch", ""))),
        "Areas": _rich_text_prop(areas_str),
        "State": _select_prop(str(claim.get("state", "working"))),
        "Started": _date_prop(claim.get("startedAt")),
        "Heartbeat": _date_prop(claim.get("heartbeatAt")),
        "Link": _url_prop(claim.get("link")),
        "Taken over from": _rich_text_prop(taken_over),
    }


def _unclaimed_properties(item: dict[str, str]) -> dict[str, Any]:
    branch = item["branch"]
    subject = item.get("subject", "")
    title = f"Unclaimed: {branch}" + (f" — {subject}" if subject else "")
    return {
        "Task": _title_prop(title),
        "Claim ID": _rich_text_prop(f"unclaimed:{branch}"),
        "Agent": _select_prop("Unclaimed"),
        "Branch": _rich_text_prop(branch),
        "Areas": _rich_text_prop(""),
        "State": _select_prop("unclaimed"),
        "Started": _date_prop(item.get("committedAt")),
        "Heartbeat": _date_prop(item.get("committedAt")),
        "Link": _url_prop(None),
        "Taken over from": _rich_text_prop(""),
    }


def _query_all_pages(
    db_id: str,
    headers: dict[str, str],
    http_fn: HttpFn,
) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        body: dict[str, Any] = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        resp = http_fn(
            "POST", f"{NOTION_API_BASE}/databases/{db_id}/query", headers, body
        )
        pages.extend(resp.get("results", []))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if not cursor:
            break
    return pages


def sync_board_to_notion(
    cwd: Path,
    *,
    token: str | None = None,
    database_id: str | None = None,
    http_fn: HttpFn = default_http,
) -> dict[str, int]:
    """Sync active claims and unclaimed branches from git to Notion."""
    resolved_token = (
        token if token is not None else os.environ.get("NOTION_TOKEN", "")
    ).strip()
    if not resolved_token:
        prefix = "::notice::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""
        print(f"{prefix}NOTION_TOKEN is not set; skipping Notion agent-board sync.")
        return {"created": 0, "updated": 0, "marked_done": 0, "skipped": 1}

    db_id = (
        database_id
        or os.environ.get("NOTION_DATABASE_ID", "").strip()
        or config.DEFAULT_NOTION_DATABASE_ID
    )
    headers = {
        "Authorization": f"Bearer {resolved_token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }

    board_ref = git_ops.resolve_board_ref(cwd, config.REMOTE_NAME, config.BOARD_BRANCH)
    claims: dict[str, dict[str, Any]] = {}
    if board_ref:
        claims, _, _ = git_ops.read_board_state(cwd, board_ref)

    sweep_info = board.cmd_sweep(cwd, dry_run=True, offline=True)
    unclaimed = sweep_info.get("unclaimed", [])

    desired: dict[str, dict[str, Any]] = {}
    for claim in claims.values():
        cid = str(claim["id"])
        desired[cid] = _claim_properties(claim)
    for item in unclaimed:
        cid = f"unclaimed:{item['branch']}"
        desired[cid] = _unclaimed_properties(item)

    existing_pages = _query_all_pages(db_id, headers, http_fn)
    by_claim_id: dict[str, dict[str, Any]] = {}
    for page in existing_pages:
        props = page.get("properties", {})
        cid = _extract_rich_text(props.get("Claim ID"))
        if cid:
            by_claim_id[cid] = page

    created = 0
    updated = 0
    marked_done = 0

    for cid, props in desired.items():
        if cid in by_claim_id:
            page_id = by_claim_id[cid]["id"]
            http_fn(
                "PATCH",
                f"{NOTION_API_BASE}/pages/{page_id}",
                headers,
                {"properties": props},
            )
            updated += 1
        else:
            http_fn(
                "POST",
                f"{NOTION_API_BASE}/pages",
                headers,
                {"parent": {"database_id": db_id}, "properties": props},
            )
            created += 1

    for cid, page in by_claim_id.items():
        if cid in desired:
            continue
        state = _extract_select(page.get("properties", {}).get("State"))
        if state in ("working", "waiting", "unclaimed"):
            http_fn(
                "PATCH",
                f"{NOTION_API_BASE}/pages/{page['id']}",
                headers,
                {"properties": {"State": _select_prop("done")}},
            )
            marked_done += 1

    return {
        "created": created,
        "updated": updated,
        "marked_done": marked_done,
        "skipped": 0,
    }


def main() -> int:
    cwd = Path.cwd().resolve()
    try:
        summary = sync_board_to_notion(cwd)
        if not summary["skipped"]:
            print(
                f"Notion sync complete: created={summary['created']}, "
                f"updated={summary['updated']}, marked_done={summary['marked_done']}"
            )
        return 0
    except (
        RuntimeError,
        OSError,
        ValueError,
        git_ops.GitError,
        board.BoardError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
