"""The switchable modules: which are on, and switching one. The list is app/module_registry.py."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog
from app.db.models_incidents import SystemIncident
from app.db.models_system import AppSetting
from app.db.session import get_db
from app.module_registry import MODULES
from app.modules.vault.personal_vault import vault_session
from app.services.module_state import OFF_KEY, ModuleStateUnreadable, off_modules

router = APIRouter(prefix="/api/modules", tags=["modules"])

BY_KEY = {module.key: module for module in MODULES}
_SWITCH_LOCK = 741_205_002  # advisory lock: one switch at a time, across processes


class ModuleRead(BaseModel):
    key: str
    name: str
    needs: list[str]
    on: bool


class ModuleList(BaseModel):
    readable: bool  # false: the stored list is broken, so everything here counts as off
    modules: list[ModuleRead]


class ModuleSwitch(BaseModel):
    on: StrictBool
    with_others: StrictBool = False  # the owner agreed to switch the linked features too


class NeedsOthers(BaseModel):
    detail: str
    also: list[str]  # these must be switched the same way; send again with `with_others`


async def _off_now(db: AsyncSession) -> tuple[set[str], bool]:
    """Switched-off modules, and whether the stored list is broken (then all count as off)."""
    try:
        return set(await off_modules(db)), False
    except ModuleStateUnreadable:
        return set(BY_KEY), True


def _listed(off: set[str], readable: bool = True) -> ModuleList:
    modules = [
        ModuleRead(key=m.key, name=m.name, needs=list(m.needs), on=m.key not in off)
        for m in MODULES
    ]
    return ModuleList(readable=readable, modules=modules)


@router.get("", response_model=ModuleList)
async def list_modules(db: AsyncSession = Depends(get_db)) -> ModuleList:
    """Every module that can be switched off, and whether it is on."""
    off, broken = await _off_now(db)
    return _listed(off, readable=not broken)


@router.put(
    "/{module_key}",
    response_model=ModuleList,
    responses={
        404: {"description": "Not a feature that can be switched"},
        409: {"model": NeedsOthers, "description": "Other features have to be switched too"},
    },
)
async def switch_module(
    module_key: str, payload: ModuleSwitch, db: AsyncSession = Depends(get_db)
) -> ModuleList | JSONResponse:
    """Switch one module on or off. Each change is written to the audit log."""
    module = BY_KEY.get(module_key)
    if module is None:
        raise HTTPException(status_code=404, detail="Not a feature that can be switched.")
    # Held until the commit, so two switches at once cannot overwrite each other.
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SWITCH_LOCK})
    off, broken = await _off_now(db)

    if payload.on:
        linked = [key for key in module.needs if key in off]
        sentence = "{name} needs {others}, so {others} is switched on too."
    else:
        linked = [m.key for m in MODULES if module.key in m.needs and m.key not in off]
        sentence = "{others} needs {name}, so {others} is switched off too."
    if linked and not payload.with_others:
        await db.rollback()
        others = " and ".join(BY_KEY[key].name for key in linked)
        refusal = NeedsOthers(detail=sentence.format(name=module.name, others=others), also=linked)
        return JSONResponse(status_code=409, content=refusal.model_dump())

    changed = [key for key in (module.key, *linked) if (key in off) == payload.on]
    if changed or broken:  # writing also mends a broken list
        off = off - set(changed) if payload.on else off | set(changed)
        await db.merge(AppSetting(key=OFF_KEY, value=sorted(off)))
        for key in changed:
            db.add(
                AuditLog(
                    action_type="MODULE_SWITCHED_ON" if payload.on else "MODULE_SWITCHED_OFF",
                    details={"module": key, "name": BY_KEY[key].name},
                    reversible=False,
                )
            )
        if broken:  # say what the new list switched off, since no switch did
            names = [m.name for m in MODULES if m.key in off]
            db.add(
                AuditLog(
                    action_type="MODULE_LIST_REPAIRED",
                    details={"off": names},
                    reversible=False,
                )
            )
            await db.execute(
                update(SystemIncident)
                .where(
                    SystemIncident.error_code == "MODULE_STATE_UNREADABLE",
                    SystemIncident.resolved_at.is_(None),
                )
                .values(resolved_at=datetime.now(UTC))
            )
    await db.commit()
    # Only when this request is what put the vault on the off list: unlocked later, to get a
    # file out, it stays unlocked while other features are switched.
    if "vault" in off and (broken or "vault" in changed):
        vault_session.lock()
    return _listed(off)
