import asyncio
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.api.schemas import (
    CategoryCreate,
    CategoryRead,
    ChosenFolder,
    FolderCounts,
    HealthResponse,
    NamingExample,
    NamingExampleRequest,
    ProjectCreate,
    ProjectNaming,
    ProjectRead,
    WatchedRootCreate,
    WatchedRootRead,
    WatchedRootUpdate,
)
from app.config import computer_name, settings
from app.db.models import Asset, AssetStatus, Category, Project, WatchedRoot
from app.db.session import get_db
from app.services import folder_picker, intake
from app.services.folder_guard import (
    paused_as_away,
    project_folder_refusal,
    protected_places,
    switch_on_refusal,
    watch_refusal,
)
from app.services.naming import template_error, wanted_name
from app.services.privacy import revoke_cloud_sends
from app.services.root_removal import StillKeepsFiles, remove_watched_root
from app.services.storage_places import cloud_folder_name, full_path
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
async def health_check(
    request: Request, response: Response, db: AsyncSession = Depends(get_db)
) -> HealthResponse:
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
    if overall != "ok" and getattr(request.app.state, "checking", False):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE  # an update is not accepted
    return HealthResponse(
        status=overall,
        database=db_status,
        pgvector=vec_status,
        redis=redis_status,
        computer=computer_name(),
    )


def _said_in_full(folder: str) -> Path:
    found = full_path(folder)
    if found is None:
        raise HTTPException(status_code=422, detail="Give the folder's full path.")
    return found


async def _refuse_unsafe_folder(db: AsyncSession, folder: Path) -> None:
    """A watched folder must exist and must not hold, or sit inside, the app, its data, models or backups."""
    if reason := await watch_refusal(db, folder):
        raise HTTPException(status_code=422, detail=f"Choose another folder: {reason}.")


INTAKE_PRIVATE = "An intake folder is always private."


async def _refuse_bad_intake(db: AsyncSession, payload: WatchedRootCreate, folder: Path) -> None:
    """An intake folder is private and lies apart from the other watched folders, so that a
    file never has two sets of rules."""
    query = select(WatchedRoot.root_path)
    if not payload.is_intake:
        query = query.where(WatchedRoot.is_intake.is_(True))
    if other := intake.overlaps(folder, (await db.scalars(query)).all()):
        raise HTTPException(
            status_code=422,
            detail="Choose another folder: an intake folder cannot lie inside another watched "
            f"folder, or hold one ({Path(other).name}).",
        )
    if not payload.is_intake:
        return
    if not payload.local_only:
        raise HTTPException(status_code=422, detail=INTAKE_PRIVATE)
    drive = await asyncio.to_thread(cloud_folder_name, folder)
    if drive and not payload.confirm_synced:
        raise HTTPException(
            status_code=409,
            detail=f"This folder is uploaded by {drive}, so files you drop here are uploaded "
            "by it. Add it again and confirm to use it anyway.",
        )


@router.post("/roots", response_model=WatchedRootRead, status_code=status.HTTP_201_CREATED)
async def create_watched_root(
    payload: WatchedRootCreate, db: AsyncSession = Depends(get_db)
) -> WatchedRoot:
    resolved = str(_said_in_full(payload.root_path))
    existing = await db.scalar(select(WatchedRoot).where(WatchedRoot.root_path == resolved))
    if existing:
        raise HTTPException(status_code=409, detail="This directory is already being watched.")
    await _refuse_unsafe_folder(db, Path(resolved))
    await _refuse_bad_intake(db, payload, Path(resolved))

    root = WatchedRoot(
        name=payload.name,
        root_path=resolved,
        local_only=payload.local_only,
        is_intake=payload.is_intake,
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
    if payload.local_only:
        await db.flush()
        await revoke_cloud_sends(db, root.id)  # an open folder around it may have files waiting
    await db.commit()
    await db.refresh(root)
    return root


_picker_open = asyncio.Lock()


@router.post("/folders/pick", response_model=ChosenFolder)
async def pick_a_folder() -> ChosenFolder:
    """Open the folder window on this computer. One at a time."""
    if _picker_open.locked():
        raise HTTPException(status_code=409, detail="The folder window is already open.")
    async with _picker_open:
        try:
            return ChosenFolder(path=await asyncio.to_thread(folder_picker.pick_folder))
        except folder_picker.PickerUnavailable as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/roots/file-counts", response_model=dict[str, FolderCounts])
async def root_file_counts(db: AsyncSession = Depends(get_db)) -> dict[str, FolderCounts]:
    """For each folder (by id): files found, files read, and files still to be read."""
    rows = await db.execute(
        select(Asset.root_id, Asset.status, func.count()).group_by(Asset.root_id, Asset.status)
    )
    gone = {AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED}
    read = {AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX}
    out: dict[str, FolderCounts] = {}
    for root_id, state, count in rows.all():
        if state in gone:
            continue
        counts = out.setdefault(str(root_id), FolderCounts(found=0, read=0, waiting=0))
        counts.found += count
        counts.read += count if state in read else 0
        counts.waiting += count if state == AssetStatus.NEW else 0
    return out


@router.get("/roots", response_model=list[WatchedRootRead])
async def list_watched_roots(db: AsyncSession = Depends(get_db)) -> list[WatchedRootRead]:
    result = await db.scalars(select(WatchedRoot).order_by(WatchedRoot.created_at.asc()))
    away = await paused_as_away(db)
    roots = [WatchedRootRead.model_validate(root) for root in result.all()]
    for root in roots:
        root.paused_as_away = not root.enabled and str(root.id) in away
    return roots


class RelocateRequest(BaseModel):
    new_path: str = Field(..., min_length=1, max_length=1024)


class Relocation(Answer):
    root_id: str
    name: str
    old_path: str
    candidates: list[str]


class Relocated(Answer):
    root_id: str
    new_path: str
    files_updated: int


@router.get("/roots/relocations", response_model=list[Relocation])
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


@router.post("/roots/{root_id}/relocate", response_model=Relocated)
async def relocate_watched_root(
    root_id: uuid.UUID, payload: RelocateRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Re-point a folder to its new place (its marker must match). Takes a database dump first."""
    from app.services.relocate import RelocateError, relocate_root

    root = await db.get(WatchedRoot, root_id)
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    new_path = _said_in_full(payload.new_path)
    await _refuse_unsafe_folder(db, new_path)
    try:
        return await relocate_root(db, root, new_path)
    except RelocateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/roots/sync-warnings")
async def root_sync_warnings(db: AsyncSession = Depends(get_db)) -> dict[str, list[str]]:
    """Folders (by id) that sit inside a cloud-synced folder, with the sync service's name."""
    from app.services.storage_places import detect_cloud_sync_folders, is_inside

    synced = detect_cloud_sync_folders()
    if not synced:
        return {}
    out: dict[str, list[str]] = {}
    for root in (await db.scalars(select(WatchedRoot))).all():
        names = [s["name"] for s in synced if is_inside(Path(root.root_path), Path(s["path"]))]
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
    if root.is_intake and changes.get("local_only") is False:
        raise HTTPException(status_code=422, detail=INTAKE_PRIVATE)
    if changes.get("enabled") and not root.enabled:
        if why := await switch_on_refusal(db, Path(root.root_path)):
            raise HTTPException(status_code=422, detail=f"This folder stays off: {why}.")
        if incident := (await paused_as_away(db)).get(str(root.id)):
            incident.resolved_at = datetime.now(UTC)
    if changes.get("folder_levels") is not None:
        changes["folder_levels"] = _folder_levels(root.root_path, changes["folder_levels"])
    for field, value in changes.items():
        if value is not None:
            setattr(root, field, value)
    if changes.get("local_only"):
        await revoke_cloud_sends(db, root.id)
    await db.commit()
    await db.refresh(root)
    return root


@router.delete("/roots/{root_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_watched_root(root_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    root = await db.get(WatchedRoot, root_id)
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    try:
        await remove_watched_root(db, root)
    except StillKeepsFiles as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _refuse_bad_templates(payload: ProjectNaming) -> None:
    """In words, so the screen can show them as they are."""
    for template, folder in ((payload.folder_template, True), (payload.name_template, False)):
        if template and (why := template_error(template, folder=folder)):
            raise HTTPException(status_code=422, detail=why)


@router.post("/projects", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(payload: ProjectCreate, db: AsyncSession = Depends(get_db)) -> Project:
    _refuse_bad_templates(payload)
    if payload.canonical_folder:
        refused = project_folder_refusal(payload.canonical_folder, await protected_places(db))
        if refused:
            raise HTTPException(status_code=422, detail=f"Choose another folder: {refused}.")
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
        canonical_folder=(
            str(full_path(payload.canonical_folder)) if payload.canonical_folder else None
        ),
        folder_template=payload.folder_template,
        name_template=payload.name_template,
        keywords=payload.keywords,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return project


@router.get("/projects", response_model=list[ProjectRead])
async def list_projects(db: AsyncSession = Depends(get_db)) -> list[ProjectRead]:
    """A folder that moves may no longer go into stays saved; the list says why."""
    result = await db.scalars(select(Project).order_by(Project.created_at.desc()))
    places = await protected_places(db)
    listed = [ProjectRead.model_validate(project) for project in result.all()]

    def say_why() -> None:  # off the event loop: a drive that is away is slow to answer
        for read in listed:
            if read.canonical_folder:
                read.folder_problem = project_folder_refusal(read.canonical_folder, places)

    await asyncio.to_thread(say_why)
    return listed


@router.post("/projects/naming-example", response_model=NamingExample)
async def naming_example(payload: NamingExampleRequest) -> dict:
    """The live example on the project form. It reads and changes no file."""
    _refuse_bad_templates(payload)
    wanted = wanted_name(
        "scan.pdf",
        "Invoice date: 5 March 2026",
        None,
        project=payload.project_name or "My project",
        folder_template=payload.folder_template,
        name_template=payload.name_template,
    )
    return {
        "before": "scan.pdf",
        "folder": "/".join(wanted.folder_parts),
        "filename": wanted.filename,
        "keeps_old_name": not payload.name_template or "{name}" in payload.name_template,
    }


@router.put("/projects/{project_id}/naming", response_model=ProjectRead)
async def set_project_naming(
    project_id: uuid.UUID, payload: ProjectNaming, db: AsyncSession = Depends(get_db)
) -> Project:
    """Saves the templates only. No file is renamed or moved by this."""
    _refuse_bad_templates(payload)
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    project.folder_template = payload.folder_template
    project.name_template = payload.name_template
    await db.commit()
    await db.refresh(project)
    return project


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
