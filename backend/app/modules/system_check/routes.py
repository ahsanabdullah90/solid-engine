"""System Check, the optional add-ons and the command-line audits."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import Asset, AssetLink, AssetStatus, WatchedRoot
from app.db.session import get_db
from app.modules.system_check.addons import (
    AddonBusy,
    describe,
    list_addons,
    start_install,
    stop_install,
)
from app.modules.system_check.check import get_system_check, with_switched_off
from app.modules.system_check.cli_audits import AuditMode, detect_cli_audit_tools, run_czkawka_audit
from app.services.embeddings import active_model
from app.services.module_state import ModuleStateUnreadable, off_modules
from app.services.ocr import SOURCE_WAITING
from app.services.transcription import SOURCE_WAITING as WAITING_TRANSCRIPT

router = APIRouter(prefix="/api")


class Computer(Answer):
    os: str
    cpu_threads: int
    ram_gb: float
    graphics: str | None
    graphics_note: str
    local_ai_on: bool
    nvidia_gpu: bool
    nvidia_vram_gb: float | None
    cuda_ready: bool
    gpu_addon_recommended: bool


class DownloadedModels(Answer):
    folder: str
    size_mb: float


class Found(Answer):
    label: str
    found: bool


class SearchIndex(Answer):
    model: str | None
    ready: int
    total: int


class ModuleReport(Answer):
    key: str
    name: str
    level: Literal["full", "reduced", "off"]
    now: str
    why: str
    improve: list[str]
    addon: str | None


class Recommendation(Answer):
    id: str
    title: str
    detail: str
    addon: str | None
    tab: Literal["system", "gpu", "backups"] | None


class SystemCheckReport(Answer):
    checked_at: str
    computer: Computer
    models: DownloadedModels
    found: list[Found]
    search_index: SearchIndex
    waiting_to_read: int
    waiting_to_transcribe: int
    modules: list[ModuleReport]
    recommendations: list[Recommendation]


class AddonStatus(Answer):
    key: str
    label: str
    ready: bool
    download_mb: int
    downloads: list[str]
    state: Literal["idle", "installing", "done", "failed"]
    step: str
    error: str | None
    note: str | None = None


class CliTools(Answer):
    czkawka_cli: bool


class CliAuditReport(Answer):
    status: Literal["ok", "unavailable", "skipped", "failed"]
    available: bool
    mode: AuditMode
    count: int
    findings: list[dict[str, Any]]
    # Only when nothing was audited or the program failed.
    reason: str | None = None


class CliAuditRequest(BaseModel):
    mode: AuditMode = "broken_files"
    root_id: uuid.UUID | None = None


async def _filed_without_link(db: AsyncSession) -> list[dict[str, Any]]:
    """Approvals made while Rules was off marked a file filed and added no link. Only counted."""
    has_link = select(AssetLink.id).where(AssetLink.asset_id == Asset.id).exists()
    count = await db.scalar(
        select(func.count()).select_from(Asset).where(Asset.status == AssetStatus.LINKED, ~has_link)
    )
    if not count:
        return []
    files = "1 file is" if count == 1 else f"{count} files are"
    return [
        {
            "id": "filed_without_link",
            "title": f"{files} marked as filed with no project or category",
            "detail": (
                "Approving while Rules was switched off did not add the link. A private category "
                "does not keep such a file private until you file it again. Nothing is changed "
                "by itself."
            ),
            "addon": None,
            "tab": None,
        }
    ]


@router.get("/system/check", response_model=SystemCheckReport, tags=["system"])
async def system_check(
    refresh: bool = Query(default=False), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """What this computer can run and the level each module works at (cached)."""
    report = await get_system_check(refresh=refresh)
    try:
        off = set(await off_modules(db))
    except ModuleStateUnreadable:
        off = None
    report = with_switched_off(report, off)
    report = {
        **report,
        "recommendations": [*report["recommendations"], *await _filed_without_link(db)],
    }
    counts = dict(
        (
            await db.execute(
                select(Asset.text_source, func.count())
                .where(Asset.text_source.in_([SOURCE_WAITING, WAITING_TRANSCRIPT]))
                .group_by(Asset.text_source)
            )
        ).all()
    )
    model = await asyncio.to_thread(active_model)
    active = Asset.status.not_in(
        [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
    )
    total = await db.scalar(select(func.count()).select_from(Asset).where(active))
    ready = (
        await db.scalar(
            select(func.count()).select_from(Asset).where(active, Asset.embedding_model == model)
        )
        if model
        else 0
    )
    return {
        **report,
        "search_index": {"model": model, "ready": int(ready or 0), "total": int(total or 0)},
        "waiting_to_read": int(counts.get(SOURCE_WAITING, 0)),
        "waiting_to_transcribe": int(counts.get(WAITING_TRANSCRIPT, 0)),
    }


@router.get("/system/addons", response_model=list[AddonStatus], tags=["system"])
async def system_addons() -> list[dict[str, Any]]:
    """Optional add-ons: ready or not, download size, install progress."""
    return await asyncio.to_thread(list_addons)


@router.get("/system/addons/{key}", response_model=AddonStatus, tags=["system"])
async def system_addon(key: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(describe, key)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown add-on.") from None


@router.post(
    "/system/addons/{key}/install", status_code=202, response_model=AddonStatus, tags=["system"]
)
async def install_system_addon(
    key: str, x_solid_confirm: str = Header(pattern="^install$")
) -> dict[str, Any]:
    """Download an add-on the user confirmed. The header stops other websites sending this."""
    try:
        return start_install(key)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown add-on.") from None
    except AddonBusy:
        raise HTTPException(status_code=409, detail="Already installing.") from None


@router.post("/system/addons/{key}/stop", response_model=AddonStatus, tags=["system"])
async def stop_system_addon(key: str) -> dict[str, Any]:
    """Stop an add-on download the owner started."""
    try:
        return await asyncio.to_thread(stop_install, key)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown add-on.") from None


# ---------------------------------------------------------------- command-line audits
@router.get("/audits/cli/status", response_model=CliTools, tags=["operations"])
async def get_cli_audit_status() -> dict[str, bool]:
    """Report availability of optional CLI audit binaries such as czkawka_cli."""
    return detect_cli_audit_tools()


@router.post(
    "/audits/cli/run",
    response_model=CliAuditReport,
    response_model_exclude_unset=True,
    tags=["operations"],
)
async def run_cli_audit_endpoint(
    payload: CliAuditRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run an optional read-only czkawka_cli audit across enabled WatchedRoots."""
    if payload.root_id is not None:
        root = await db.get(WatchedRoot, payload.root_id)
        if not root:
            raise HTTPException(status_code=404, detail="Watched root not found.")
        dirs = [root.root_path]
    else:
        roots = list(
            (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
        )
        dirs = [r.root_path for r in roots]

    return await asyncio.to_thread(run_czkawka_audit, dirs, mode=payload.mode)
