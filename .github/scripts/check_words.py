"""The running app's database finds what search must find (full-text words).

Run by e2e.py with the app's own Python while the app is up, so on Windows it is the launcher's
PostgreSQL with that PC's text settings that is asked, not only the Linux one of the tests.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from sqlalchemy import text  # noqa: E402

from app.db.session import engine  # noqa: E402

FOUND = (  # (the text kept, the question)
    ("مارچ کا بجلی کا بل", "بجلی"),
    ("كرايہ", "کرایہ"),  # Arabic kaf and yeh, asked for in Urdu letters
    ("CNIC: 12345-1234567-1", "1234567"),
    ("car_insurance-2024.pdf", "insur"),
    ("رسید ۲۰۲۴", "2024"),
    ("Müller Straße", "müller"),
)


async def missed() -> list[int]:
    ask = text(
        "SELECT to_tsvector('simple'::regconfig, se_search_words(:kept)) @@ se_search_query(:q)"
    )
    async with engine.connect() as db:
        found = [await db.scalar(ask, {"kept": kept, "q": q}) for kept, q in FOUND]
    await engine.dispose()
    return [number for number, hit in enumerate(found, 1) if not hit]


if __name__ == "__main__":
    lost = asyncio.run(missed())
    print(f"Words not found: {lost}" if lost else f"All {len(FOUND)} word questions were answered.")
    raise SystemExit(1 if lost else 0)
