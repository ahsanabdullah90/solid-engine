"""Empty tables for a database test. Emptying takes a tenth of the time building them does."""

from __future__ import annotations

from sqlalchemy import text

from app.db.session import Base, create_tables_dev, engine


def _only_a_test_database() -> None:
    """The one place that empties a database: it refuses the app's own, mark or no mark."""
    name = engine.url.database or ""
    if "test" not in name.lower():
        raise RuntimeError(f"refusing to empty a database not named for tests: {name}")


async def empty_tables() -> None:
    """Every table of the models there and empty, with ids counting from the start."""
    _only_a_test_database()  # before anything connects
    await create_tables_dev()  # makes only what is missing
    names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
