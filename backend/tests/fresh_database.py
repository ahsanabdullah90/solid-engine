"""Empty tables for a database test. Emptying takes a tenth of the time building them does."""

from __future__ import annotations

from sqlalchemy import text

from app.db.session import Base, create_tables_dev, engine


async def empty_tables() -> None:
    """Every table of the models there and empty, with ids counting from the start."""
    await create_tables_dev()  # makes only what is missing
    names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
