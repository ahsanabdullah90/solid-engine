import asyncio
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    CategoryCreate,
    CategoryRead,
    HealthResponse,
    ProjectCreate,
    ProjectRead,
    WatchedRootCreate,
    WatchedRootRead,
    WatchedRootUpdate,
)
from app.config import settings
from app.db.models import Category, Project, WatchedRoot
from app.db.session import get_db
from app.services.root_removal import remove_watched_root
from app.services.workload import normalize_folder_key

router = APIRouter(prefix="/api", tags=["foundation"])


def _folder_levels(root_path: str, levels: dict[str, str] | None) -> dict[str, str]:
    """Store subfolder levels by their path inside the watched folder (422 if outside)."""
    try:
        return {normalize_folder_key(root_path, k): v for k, v in (levels or {}).items()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "project"


@router.get("/health", response_model=HealthResponse)
async def health_check(db: AsyncSession = Depends(get_db)) -> HealthResponse:
    db_status = "ok"
    vec_status = "ok"
    redis_status = "ok"

    try:
        await db.execute(text("SELECT 1"))
        has_vec = await db.scalar(
            text("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'vector')")
        )
        if not has_vec:
            vec_status = "missing"
    except Exception as exc:
        db_status = f"error: {exc}"
        vec_status = "unknown"

    try:
        redis_client = Redis.from_url(settings.redis_url)
        await redis_client.ping()
        await redis_client.aclose()
    except Exception as exc:
        redis_status = f"error: {exc}"

    overall = (
        "ok" if db_status == "ok" and vec_status == "ok" and redis_status == "ok" else "degraded"
    )
    return HealthResponse(
        status=overall, database=db_status, pgvector=vec_status, redis=redis_status
    )


async def _refuse_unsafe_folder(db: AsyncSession, folder: Path) -> None:
    """A watched folder must exist and must not hold, or sit inside, the app, its data, models or backups."""
    from app.config import REPO_ROOT
    from app.services.backup_runner import _is_inside, get_backup_target
    from app.services.local_runtime import data_root

    if not folder.is_dir():
        raise HTTPException(status_code=422, detail="That folder does not exist.")
    protected = [REPO_ROOT, data_root(), Path(settings.models_dir)]
    target = await get_backup_target(db)
    if target:
        protected.append(Path(target))
    for raw in protected:
        place = raw.expanduser().resolve()
        if _is_inside(folder, place) or _is_inside(place, folder):
            raise HTTPException(
                status_code=422,
                detail="This folder holds, or sits inside, the app, its database, its models or the backup place. Choose another folder.",
            )


@router.post("/roots", response_model=WatchedRootRead, status_code=status.HTTP_201_CREATED)
async def create_watched_root(
    payload: WatchedRootCreate, db: AsyncSession = Depends(get_db)
) -> WatchedRoot:
    resolved = str(Path(payload.root_path).expanduser().resolve())
    existing = await db.scalar(select(WatchedRoot).where(WatchedRoot.root_path == resolved))
    if existing:
        raise HTTPException(status_code=409, detail="This directory is already being watched.")
    await _refuse_unsafe_folder(db, Path(resolved))

    root = WatchedRoot(
        name=payload.name,
        root_path=resolved,
        local_only=payload.local_only,
        is_project_container=payload.is_project_container,
        ignore_globs=payload.ignore_globs
        if payload.ignore_globs is not None
        else settings.default_ignore_globs,
        use_polling=payload.use_polling,
        poll_interval_seconds=payload.poll_interval_seconds,
        processing_level=payload.processing_level,
        folder_levels=_folder_levels(resolved, payload.folder_levels),
    )
    db.add(root)
    await db.commit()
    await db.refresh(root)
    return root


@router.get("/roots", response_model=list[WatchedRootRead])
async def list_watched_roots(db: AsyncSession = Depends(get_db)) -> list[WatchedRoot]:
    result = await db.scalars(select(WatchedRoot).order_by(WatchedRoot.created_at.asc()))
    return list(result.all())


class RelocateRequest(BaseModel):
    new_path: str = Field(..., min_length=1, max_length=1024)


@router.get("/roots/relocations")
async def root_relocations(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """Watched folders that are gone from their path, and where their own marker was found instead."""
    from app.services.root_marker import find_relocated_folder

    out: list[dict] = []
    for root in (await db.scalars(select(WatchedRoot))).all():
        if await asyncio.to_thread(Path(root.root_path).is_dir):
            continue
        found = await asyncio.to_thread(find_relocated_folder, str(root.id), root.root_path)
        out.append(
            {
                "root_id": str(root.id),
                "name": root.name,
                "old_path": root.root_path,
                "candidates": found,
            }
        )
    return out


@router.post("/roots/{root_id}/relocate")
async def relocate_watched_root(
    root_id: uuid.UUID, payload: RelocateRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Re-point a folder to its new place (its marker must match). Takes a database dump first."""
    from app.services.relocate import RelocateError, relocate_root

    root = await db.get(WatchedRoot, root_id)
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    new_path = Path(payload.new_path).expanduser().resolve()
    await _refuse_unsafe_folder(db, new_path)
    try:
        return await relocate_root(db, root, new_path)
    except RelocateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/roots/sync-warnings")
async def root_sync_warnings(db: AsyncSession = Depends(get_db)) -> dict[str, list[str]]:
    """Folders (by id) that sit inside a cloud-synced folder, with the sync service's name."""
    from app.services.backup_runner import _is_inside, detect_cloud_sync_folders

    synced = detect_cloud_sync_folders()
    if not synced:
        return {}
    out: dict[str, list[str]] = {}
    for root in (await db.scalars(select(WatchedRoot))).all():
        names = [s["name"] for s in synced if _is_inside(Path(root.root_path), Path(s["path"]))]
        if names:
            out[str(root.id)] = names
    return out


@router.patch("/roots/{root_id}", response_model=WatchedRootRead)
async def update_watched_root(
    root_id: uuid.UUID, payload: WatchedRootUpdate, db: AsyncSession = Depends(get_db)
) -> WatchedRoot:
    root = await db.get(WatchedRoot, root_id)
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("folder_levels") is not None:
        changes["folder_levels"] = _folder_levels(root.root_path, changes["folder_levels"])
    for field, value in changes.items():
        if value is not None:
            setattr(root, field, value)
    await db.commit()
    await db.refresh(root)
    return root


@router.delete("/roots/{root_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_watched_root(root_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    root = await db.get(WatchedRoot, root_id)
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    await remove_watched_root(db, root)


@router.post("/projects", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(payload: ProjectCreate, db: AsyncSession = Depends(get_db)) -> Project:
    slug = _slugify(payload.name)
    existing = await db.scalar(
        select(Project).where((Project.name == payload.name) | (Project.slug == slug))
    )
    if existing:
        raise HTTPException(
            status_code=409, detail="A project with this name or slug already exists."
        )

    project = Project(
        name=payload.name,
        slug=slug,
        description=payload.description,
        canonical_folder=payload.canonical_folder,
        keywords=payload.keywords,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return project


@router.get("/projects", response_model=list[ProjectRead])
async def list_projects(db: AsyncSession = Depends(get_db)) -> list[Project]:
    result = await db.scalars(select(Project).order_by(Project.created_at.desc()))
    return list(result.all())


@router.get("/categories", response_model=list[CategoryRead])
async def list_categories(db: AsyncSession = Depends(get_db)) -> list[Category]:
    result = await db.scalars(select(Category).order_by(Category.name.asc()))
    return list(result.all())


@router.post("/categories", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(payload: CategoryCreate, db: AsyncSession = Depends(get_db)) -> Category:
    if payload.parent_id is not None:
        parent = await db.get(Category, payload.parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="Parent category not found.")

    parent_cond = (
        Category.parent_id.is_(None)
        if payload.parent_id is None
        else Category.parent_id == payload.parent_id
    )
    existing = await db.scalar(
        select(Category).where(
            parent_cond,
            func.lower(Category.name) == payload.name.strip().lower(),
        )
    )
    if existing:
        raise HTTPException(
            status_code=409,
            detail="A category with this name already exists under the same parent.",
        )

    category = Category(
        name=payload.name.strip(),
        parent_id=payload.parent_id,
        description=payload.description,
        is_sensitive=payload.is_sensitive,
    )
    db.add(category)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="A category with this name already exists under the same parent.",
        ) from exc
    await db.refresh(category)
    return category
