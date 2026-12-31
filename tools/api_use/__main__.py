"""CLI: ``python -m tools.api_use``.

Prints which screen files use each API call. Only reads; nothing is changed.

Screens mostly call ``api.<name>()`` from ``api/client.ts``, some through a question written in
``api/queries.ts``; both are followed to the address. A few screens write the address themselves.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENT = "api/client.ts"
QUERIES = "api/queries.ts"
HTTP_METHODS = ("get", "post", "put", "patch", "delete")

# The quote that opens a string starting with /api/.
ADDRESS = re.compile(r"""["'`](?=/api/)""")
METHOD = re.compile(r"""\bmethod:\s*["'](\w+)["']""")
API_USE = re.compile(r"\bapi\s*\.\s*(\w+)")
CLIENT_NAME = re.compile(r"^  (\w+):", re.MULTILINE)
QUERY_NAME = re.compile(r"^export const (\w+)", re.MULTILINE)
QUERY_IMPORT = re.compile(
    r"""import\s*\{([^}]*)\}\s*from\s*["'](?:\.{1,2}/)+(?:api/)?queries["']"""
)

Call = tuple[str, str]  # method and path


@dataclass
class Report:
    used: dict[Call, dict[str, bool]]  # screen file -> False when the match is only a guess
    unused: list[Call]
    missing: dict[Call, set[str]]


def _by_path(call: Call) -> tuple[str, str]:
    return call[1], call[0]


def api_calls(spec: Path) -> list[Call]:
    paths = json.loads(spec.read_text(encoding="utf-8"))["paths"]
    calls = [
        (method.upper(), path)
        for path, item in paths.items()
        for method in item
        if method in HTTP_METHODS
    ]
    return sorted(calls, key=_by_path)


def _without_comments(text: str) -> str:
    """Blank the comment lines, so an address or a call named in one does not count."""
    return "\n".join(
        "" if line.lstrip().startswith(("//", "/*", "*", "{/*")) else line
        for line in text.splitlines()
    )


def _read_address(text: str, start: int) -> tuple[str, int]:
    """The string that opens at ``start``, each ``${...}`` written as ``{}``, and where it ends."""
    quote = text[start]
    parts: list[str] = []
    i = start + 1
    while i < len(text) and text[i] != quote:
        if quote == "`" and text.startswith("${", i):
            depth = 1
            i += 2
            while i < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[i], 0)
                i += 1
            parts.append("{}")
        else:
            parts.append(text[i])
            i += 1
    return "".join(parts), i + 1


def _clean_path(address: str) -> str:
    path = re.sub(r"(\{\})+", "{}", address.split("?", 1)[0].rstrip("/"))
    # A variable right after some text holds a query or a page number: check{} is check.
    return re.sub(r"(?<=[^/])\{\}(?=/|$)", "", path)


def _method_after(text: str, start: int) -> str:
    """The method written in the rest of the same call; GET when none is written."""
    depth = 0
    end = start
    while end < len(text):
        char = text[end]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char == ";" and depth == 0:
            break
        end += 1
    found = METHOD.search(text, start, end)
    return found.group(1).upper() if found else "GET"


def _written_calls(text: str) -> list[tuple[int, Call]]:
    """Each address written in ``text``: where it starts, and its method and path."""
    calls = []
    for opening in ADDRESS.finditer(text):
        address, end = _read_address(text, opening.start())
        calls.append((opening.start(), (_method_after(text, end), _clean_path(address))))
    return calls


def _owner(names: list[re.Match[str]], position: int) -> str | None:
    """The last name written before ``position``."""
    before = [found.group(1) for found in names if found.start() < position]
    return before[-1] if before else None


def _is_screen_code(relative: Path) -> bool:
    return (
        relative.suffix in (".ts", ".tsx")
        and not relative.name.endswith(".d.ts")
        and ".test." not in relative.name
        and "__tests__" not in relative.parts
    )


def screen_calls(src: Path) -> dict[Call, set[str]]:
    """Every call written in the screen code, with the screen files that make it."""
    if not src.is_dir():
        raise FileNotFoundError(f"No folder {src}")
    texts = {
        path.relative_to(src).as_posix(): _without_comments(path.read_text(encoding="utf-8"))
        for path in sorted(src.rglob("*"))
        if _is_screen_code(path.relative_to(src))
    }
    client = texts.pop(CLIENT, "")
    queries = texts.get(QUERIES, "")

    query_names = list(QUERY_NAME.finditer(queries))
    query_uses: dict[str, set[str]] = {}
    for use in API_USE.finditer(queries):
        query = _owner(query_names, use.start())
        if query:
            query_uses.setdefault(query, set()).add(use.group(1))

    users: dict[str, set[str]] = {}  # name in api/client.ts -> screen files
    for name, text in texts.items():
        if name == QUERIES:
            continue
        used = set(API_USE.findall(text))
        for imported in QUERY_IMPORT.findall(text):
            for query in re.findall(r"\w+", imported):
                used |= query_uses.get(query, set())
        for method_name in used:
            users.setdefault(method_name, set()).add(name)

    calls: dict[Call, set[str]] = {}
    api_start = client.find("export const api = {")
    client_names = list(CLIENT_NAME.finditer(client, api_start)) if api_start >= 0 else []
    for position, call in _written_calls(client):
        owner = _owner(client_names, position)
        calls.setdefault(call, set()).update(users.get(owner, set()) if owner else {CLIENT})
    for name, text in texts.items():
        for _, call in _written_calls(text):
            calls.setdefault(call, set()).add(name)
    return calls


def _score(code: str, real: str) -> tuple[int, int] | None:
    """How well a path in the code fits an API path; lower is better, None is no fit."""
    ours, theirs = code.split("/"), real.split("/")
    if len(ours) != len(theirs):
        return None
    guessed = loose = 0
    for mine, part in zip(ours, theirs, strict=True):
        if mine == part:
            continue
        if part.startswith("{"):
            loose += mine != "{}"
        elif mine == "{}":
            guessed += 1
        else:
            return None
    return guessed, loose


def compare(api: list[Call], calls: dict[Call, set[str]]) -> Report:
    used: dict[Call, dict[str, bool]] = {}
    missing: dict[Call, set[str]] = {}
    for (method, path), files in calls.items():
        scores = {
            real: score
            for real in api
            if real[0] == method and (score := _score(path, real[1])) is not None
        }
        if not scores:
            missing[(method, path)] = files
            continue
        best = min(scores.values())
        for real, score in scores.items():
            if score == best:
                screens = used.setdefault(real, {})
                for name in files:
                    screens[name] = screens.get(name, False) or best[0] == 0
    return Report(
        used={call: used[call] for call in api if used.get(call)},
        unused=[call for call in api if not used.get(call)],
        missing={call: missing[call] for call in sorted(missing, key=_by_path)},
    )


def _rows(rows: list[tuple[Call, str]]) -> list[str]:
    labels = [(f"{method} {path}", files) for (method, path), files in rows]
    width = max((len(label) for label, _ in labels), default=0)
    return [f"{label:<{width}}  {files}".rstrip() for label, files in labels] or ["none"]


def format_report(report: Report) -> str:
    used = [
        (call, ", ".join(name if sure else f"{name} (?)" for name, sure in sorted(files.items())))
        for call, files in report.used.items()
    ]
    unused = [(call, "") for call in report.unused]
    missing = [
        (call, ", ".join(sorted(files)) or f"only {CLIENT} (no screen uses it)")
        for call, files in report.missing.items()
    ]
    lines = [
        f"API calls that screens use ({len(used)}):",
        *_rows(used),
        "(?) = part of the address is filled in while the app runs, so this use is a guess.",
        "",
        f"API calls that no screen uses ({len(unused)}):",
        *_rows(unused),
        "",
        f"Calls in screens that the API does not have ({len(missing)}):",
        *_rows(missing),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.api_use",
        description="Show which screen files use each API call. Nothing is changed.",
    )
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="Repo folder to read")
    args = parser.parse_args(argv)

    try:
        api = api_calls(args.repo / "backend" / "openapi.json")
        calls = screen_calls(args.repo / "frontend" / "src")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2

    print(format_report(compare(api, calls)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
