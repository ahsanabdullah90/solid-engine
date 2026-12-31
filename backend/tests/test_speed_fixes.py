"""Requests made faster for large libraries still answer as before."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.api import routes_activity
from app.db.models import ActivityEvent
from app.services import file_map

BASES = ["/", "/a", "/a/b", "/a/b/", "/a b/c", "/a/[x]", "rel/a"]
FILES = ["/a", "/a/b", "/a/b/f.txt", "/a/bc/f.txt", "/a b/c/d/e", "/x", "/a/[x]/y", "rel/a/f"]


@pytest.mark.parametrize("base", BASES)
def test_inside_a_folder_matches_pathlib(base: str) -> None:
    for name in FILES:
        file, folder = Path(name), Path(base)
        expected = file.relative_to(folder).as_posix() if file.is_relative_to(folder) else None
        assert file_map._inside(str(file), base) == expected, (name, base)


@pytest.mark.skipif(os.name != "nt", reason="Windows compares paths without regard to case")
@pytest.mark.parametrize("folder", ["C:\\Docs", "C:\\İndex", "C:\\"])
def test_a_file_named_in_another_case_is_inside_and_shown_as_written(folder: str) -> None:
    file = folder.rstrip("\\").replace("C:", "c:").replace("Docs", "docs") + "\\Büro\\x.txt"
    assert file_map._inside(file, folder) == "Büro/x.txt"


async def test_names_are_looked_up_in_batches_one_query_can_carry() -> None:
    rows = [
        ActivityEvent(
            id=uuid.uuid4(),
            at=datetime.now(UTC),
            actor="user",
            action="x",
            target_kind="asset",
            target_id=str(uuid.uuid4()),
            result="ok",
            duration_ms=1,
            count=1,
        )
        for _ in range(40_000)
    ]
    sizes: list[int] = []

    async def asked(statement: Any) -> Any:
        sizes.append(
            max(len(v) for v in statement.compile().params.values() if isinstance(v, list))
        )
        return SimpleNamespace(all=list)

    db = SimpleNamespace(execute=asked, scalars=asked)

    assert len(await routes_activity._entries(db, rows)) == 40_000
    assert max(sizes) <= 10_000 and len(sizes) == 8
