"""A bug report may be shown to others: no number, folder or name of this PC's owner is in it."""

from __future__ import annotations

from typing import ClassVar

import pytest

from app.config import REPO_ROOT
from app.db.session import engine
from app.services.incidents import (
    record_incident,
    redact_for_sharing,
)

PRIVATE = {
    "identity card": ("card 35201-1234567-1 on file", "35201"),
    "identity card, plain": ("CNIC 3520112345671", "3520112345671"),
    "IBAN": ("send to PK36SCBL0000001123456702", "1123456702"),
    "account number": ("account no 0123-456789012", "456789012"),
    "payment card": ("paid with 4111 1111 1111 1111", "1111 1111"),
    "passport": ("passport no AB1234567", "AB1234567"),
    "mobile": ("call 0300-1234567", "1234567"),
    "Windows path": (r"cannot open 'C:\Users\Sam Khan\Tax 2025\return.pdf'", "Sam Khan"),
    "Windows path, forward": ("cannot open D:/Family/Sam Khan/scan.jpg", "Khan"),
    "network path": (r"missing \\nas\Sam\will.docx", "will"),
    "Linux path": ("no such file: '/home/sam/clinic notes.txt'", "clinic"),
    "apostrophe, double quoted": (r'''open "C:\Users\Sam O'Brien\Tax 2025\return.pdf"''', "Brien"),
    "apostrophe, single quoted": (r"open 'C:\Users\Sam O'Brien\Tax 2025\return.pdf'", "Brien"),
    "apostrophe, unquoted": (r"open C:\Users\James' stuff\return.pdf", "stuff"),
    "removable drive": ("open '/run/media/sam/USB/clinic.pdf'", "clinic"),
    "removable drive, unquoted": ("open /run/media/sam/USB/clinic.pdf", "sam"),
}


@pytest.mark.parametrize(("text", "secret"), PRIVATE.values(), ids=PRIVATE)
def test_nothing_private_survives(text: str, secret: str) -> None:
    cleaned = redact_for_sharing(text)
    assert secret not in cleaned
    assert "[REDACTED" in cleaned or "[path]" in cleaned


def test_what_a_report_needs_is_kept() -> None:
    trace = f'File "{REPO_ROOT / "backend" / "app" / "main.py"}", line 42, in start'
    assert "main.py" in redact_for_sharing(trace) and "line 42" in redact_for_sharing(trace)
    assert redact_for_sharing(r"cannot open 'C:\Data\a b.pdf'") == "cannot open '[path].pdf'"
    plain = "HTTP 500 from http://127.0.0.1:8000/api/assets after 3000 ms, 12 files"
    assert redact_for_sharing(plain) == plain


async def test_the_app_keeps_the_path_and_the_report_does_not_show_it(
    tmp_path, monkeypatch
) -> None:
    path = r"D:\Family\Sam\scan.pdf"
    log = tmp_path / "crash.jsonl"

    class Db:
        rows: ClassVar[list] = []

        def add(self, row) -> None:
            self.rows.append(row)

        async def commit(self) -> None:
            pass

    async def silent(*args, **kwargs) -> None:
        pass

    monkeypatch.setattr("app.services.incidents.publish_event", silent)
    await record_incident(
        service="storage",
        severity="CRITICAL",
        error_code="BYTES_CHANGED",
        message=f"changed: {path}",
        context={"paths": [path]},
        db=Db(),
        log_path=log,
    )
    assert Db.rows[0].context == {"paths": [path]} and path in Db.rows[0].message
    shared = log.read_text(encoding="utf-8")
    assert "Family" not in shared and "Sam" not in shared and "[path].pdf" in shared
    # The private names are read in a session of its own, even with a stand-in database. Its
    # connection belongs to this test's event loop: left in the pool, a later test would get it.
    await engine.dispose()
