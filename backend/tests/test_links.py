"""Every link in app/links.py is filled by both processes, and an empty one is an error."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.links import Link, LinkEmpty

BACKEND = Path(__file__).resolve().parents[1]
CHECK = """
import {process}
from app import links

found = [value for value in vars(links).values() if isinstance(value, links.Link)]
assert found, "no links"
for link in found:
    link.get()
"""


@pytest.mark.parametrize("process", ["app.main", "app.workers.arq_worker"])
def test_a_process_fills_every_link_when_it_starts(process: str) -> None:
    # A new interpreter, so links filled by another test cannot hide a missing call.
    proc = subprocess.run(
        [sys.executable, "-c", CHECK.format(process=process)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_an_empty_link_is_an_error() -> None:
    empty: Link[str] = Link("example")
    with pytest.raises(LinkEmpty, match="example"):
        empty.get()
    empty.fill("here")
    assert empty.get() == "here"
