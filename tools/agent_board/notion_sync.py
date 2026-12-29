"""One-way Notion mirror of the plan's phases and steps, from STATUS.md (stdlib only)."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import config, git_ops, plan

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

MAX_TRIES = 5

HttpFn = Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]]


def default_http(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform an HTTP JSON request using urllib.request."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    for attempt in range(MAX_TRIES):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            # Notion allows about three requests a second and says how long to wait.
            if exc.code == 429 and attempt + 1 < MAX_TRIES:
                time.sleep(float(exc.headers.get("Retry-After") or 1))
                continue
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Notion API {method} {url} -> {exc.code}: {body}") from exc
    raise RuntimeError(f"Notion API {method} {url}: no answer")


def _rich_text_prop(text: str) -> dict[str, Any]:
    content = text[:2000]
    return {"rich_text": [{"type": "text", "text": {"content": content}}] if content else []}


def _title_prop(text: str) -> dict[str, Any]:
    return {"title": [{"type": "text", "text": {"content": (text or "Untitled")[:2000]}}]}


def _select_prop(value: str) -> dict[str, Any]:
    return {"select": {"name": value}}


def _date_prop(iso_str: str | None) -> dict[str, Any]:
    return {"date": {"start": iso_str} if iso_str else None}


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


def _row_properties(row: plan.Row) -> dict[str, Any]:
    # The database began as a list of claims: its other columns are left empty.
    return {
        "Task": _title_prop(row.title),
        "Claim ID": _rich_text_prop(row.key),
        "Agent": {"select": None},
        "Branch": _rich_text_prop(""),
        "Areas": _rich_text_prop(f"Phase {row.phase}"),
        "State": _select_prop(row.state),
        "Started": _date_prop(row.date),
        "Heartbeat": _date_prop(None),
        "Link": {"url": None},
        "Taken over from": _rich_text_prop(""),
    }


def _is_current(page: dict[str, Any], row: plan.Row) -> bool:
    props = page.get("properties", {})
    title = "".join(
        str(item.get("plain_text", "")) for item in (props.get("Task") or {}).get("title") or []
    )
    date = ((props.get("Started") or {}).get("date") or {}).get("start")
    return (
        title == row.title and _extract_select(props.get("State")) == row.state and date == row.date
    )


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
        resp = http_fn("POST", f"{NOTION_API_BASE}/databases/{db_id}/query", headers, body)
        pages.extend(resp.get("results", []))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if not cursor:
            break
    return pages


def sync_plan_to_notion(
    cwd: Path,
    *,
    token: str | None = None,
    database_id: str | None = None,
    previous: str | None = None,
    http_fn: HttpFn = default_http,
) -> dict[str, int]:
    """Write one row per phase and step; close the claim rows of the old mirror.

    ``previous`` is the commit before a push: when its table reads the same, nothing is sent.
    """
    summary = {"created": 0, "updated": 0, "marked_done": 0, "skipped": 1}
    prefix = "::notice::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""
    resolved_token = (token if token is not None else os.environ.get("NOTION_TOKEN", "")).strip()
    if not resolved_token:
        print(f"{prefix}NOTION_TOKEN is not set; skipping the Notion sync.")
        return summary

    rows = plan.parse_plan((cwd / "STATUS.md").read_text(encoding="utf-8"))
    if previous and _plan_at(cwd, previous) == rows:
        print(f"{prefix}The plan table did not change; nothing to send to Notion.")
        return summary
    summary["skipped"] = 0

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
    by_key: dict[str, dict[str, Any]] = {}
    for page in _query_all_pages(db_id, headers, http_fn):
        key = _extract_rich_text(page.get("properties", {}).get("Claim ID"))
        if key:
            by_key[key] = page

    for row in rows:
        page = by_key.get(row.key)
        if page is None:
            http_fn(
                "POST",
                f"{NOTION_API_BASE}/pages",
                headers,
                {"parent": {"database_id": db_id}, "properties": _row_properties(row)},
            )
            summary["created"] += 1
        elif not _is_current(page, row):
            http_fn(
                "PATCH",
                f"{NOTION_API_BASE}/pages/{page['id']}",
                headers,
                {"properties": _row_properties(row)},
            )
            summary["updated"] += 1

    keys = {row.key for row in rows}
    for key, page in by_key.items():
        if key in keys:
            continue
        state = _extract_select(page.get("properties", {}).get("State"))
        if state in ("working", "waiting", "unclaimed"):
            http_fn(
                "PATCH",
                f"{NOTION_API_BASE}/pages/{page['id']}",
                headers,
                {"properties": {"State": _select_prop("done")}},
            )
            summary["marked_done"] += 1

    return summary


def _plan_at(cwd: Path, ref: str) -> list[plan.Row] | None:
    """The table as it was at ``ref``, or None when it cannot be read."""
    proc = git_ops.run_git(["show", f"{ref}:STATUS.md"], cwd, check=False)
    if proc.returncode != 0:
        return None
    try:
        return plan.parse_plan(proc.stdout)
    except ValueError:
        return None


def main() -> int:
    cwd = Path.cwd().resolve()
    try:
        summary = sync_plan_to_notion(cwd, previous=os.environ.get("PREVIOUS_SHA", "").strip())
        if not summary["skipped"]:
            print(
                f"Notion sync complete: created={summary['created']}, "
                f"updated={summary['updated']}, marked_done={summary['marked_done']}"
            )
        return 0
    except (RuntimeError, OSError, ValueError, git_ops.GitError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
