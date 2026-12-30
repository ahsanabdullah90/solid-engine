"""CLI: ``python -m tools.baseline`` (with the app's Python), after a trial scan.

Writes a report of counts and types to ``.local/baseline/``. ``--compare OLD NEW`` shows two
reports side by side. Nothing is sent anywhere and nothing in the database is changed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from .core import build, compare, render

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND = REPO_ROOT / "backend"


async def take_report(out: Path) -> Path:
    from app.db.models import AssetStatus, DuplicateGroupStatus, DuplicateMatchType
    from app.db.session import AsyncSessionLocal, engine
    from app.services.readers.items import Reason
    from app.version import running_version

    from .collect import collect

    try:
        async with AsyncSessionLocal() as db:
            rows = await collect(db)
    finally:
        await engine.dispose()
    now = datetime.now().astimezone()
    report: dict[str, Any] = build(
        rows,
        reasons={r.value for r in Reason},
        states={s.value for s in AssetStatus},
        match_kinds={m.value for m in DuplicateMatchType},
        group_states={s.value for s in DuplicateGroupStatus},
        version=running_version(),
        computer=platform.node(),
        taken_at=now.isoformat(timespec="seconds"),
    )
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{now.strftime('%Y-%m-%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    path.with_suffix(".md").write_text(render(report), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.baseline",
        description="Count what the app has made of your files. Names and content are never read out.",
    )
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("OLD", "NEW"))
    args = parser.parse_args(argv)
    if args.compare:
        try:
            old, new = (json.loads(p.read_text(encoding="utf-8")) for p in args.compare)
        except (OSError, ValueError) as exc:
            print(f"Stopped: a report could not be read ({type(exc).__name__}).", file=sys.stderr)
            return 2
        print(compare(old, new), end="")
        return 0
    sys.path.insert(0, str(BACKEND))
    try:
        path = asyncio.run(take_report(REPO_ROOT / ".local" / "baseline"))
    except Exception as exc:
        # A database error can repeat stored values, so only its kind is printed.
        print(f"Stopped ({type(exc).__name__}). Is Solid Engine running?", file=sys.stderr)
        return 1
    print(f"Report: {path.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
