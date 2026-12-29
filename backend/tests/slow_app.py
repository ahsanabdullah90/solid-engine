"""A tiny app for the tests: one request that takes a while."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI

app = FastAPI()


@app.post("/api/cloud/slow")
async def slow() -> dict:
    await asyncio.sleep(3)
    return {"done": True}
