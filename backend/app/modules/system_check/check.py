"""System check: what this computer can run, and the level each module works at.

``detect_profile`` looks at the hardware, optional add-ons, tools and keys. ``assess_modules``
turns that into Full / Reduced / Off per module, with what it uses now, why it is not higher
and what would raise it. The result is cached; ``refresh=True`` checks again (after the user
installs something), so modules move up a level without any configuration.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import platform
import shutil
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from app.config import settings
from app.db.session import AsyncSessionLocal
from app.links import backup_facts
from app.services import local_ai, model_store
from app.services.database_copy import update_copies, update_copies_dir
from app.services.embeddings import RUNTIME_MB, SMALL_MB, runtime_ready, small_model_ready
from app.services.hardware import cuda_ready, graphics, ram_gb
from app.services.local_ai import OLLAMA_MB, model_mb, pick_local_model
from app.services.local_runtime import (
    PG_FILES_VERSION,
    PGVECTOR_VERSION,
    data_root,
    database_copy_folders,
    pg_binary,
    pinned_pg_binary,
    uses_local_database,
)
from app.services.ocr import tesseract_available, windows_ocr_available
from app.services.storage_places import (
    cloud_folder_name,
    detect_cloud_sync_folders,
    get_backup_target,
)
from app.services.transcription import (
    MODEL_MB,
    PACKAGE_MB,
    choose_model,
    model_ready,
    package_ready,
)

logger = logging.getLogger("solid_engine.system_check")

Level = Literal["full", "reduced", "off"]

# Python add-ons that unlock features (import name -> what it is, for the panel).
OPTIONAL_PACKAGES: dict[str, str] = {
    "sentence_transformers": "Smart search add-on",
    "docling": "Scan reader (Docling)",
    "faster_whisper": "Transcription add-on (faster-whisper)",
    "torch": "PyTorch (needed to use an NVIDIA card)",
    "imagehash": "Similar-photo finder",
    "googleapiclient": "Google Drive connector",
}
# Programs found on PATH.
OPTIONAL_TOOLS: dict[str, str] = {
    "ollama": "Ollama (local AI)",
    "rclone": "rclone (cloud storage)",
    "restic": "restic (backup history)",
    "age": "age (encryption)",
    "robocopy": "robocopy (Windows copy)",
    "rsync": "rsync (copy)",
    "czkawka_cli": "czkawka (duplicate audit)",
    "7z": "7-Zip (archives)",
    "winget": "winget (Windows installer)",
}
CACHE_SECONDS = 300


@dataclass(frozen=True)
class SystemProfile:
    """What was found on this computer. Defaults describe a computer with nothing extra."""

    os_name: str
    cpu_threads: int
    ram_gb: float
    gpu_name: str | None = None
    nvidia_vram_gb: float | None = None  # set only for an NVIDIA card
    cuda_ready: bool = False  # PyTorch can use that card
    local_ai_on: bool = True  # the user's "Local AI" switch (ENABLE_LOCAL_GPU)
    packages: frozenset[str] = field(default_factory=frozenset)
    tools: frozenset[str] = field(default_factory=frozenset)
    ollama_running: bool = False
    ollama_model_ready: bool = False
    cloud_keys: frozenset[str] = field(default_factory=frozenset)  # "deepseek", "claude"
    backup_target: bool = False  # a backup place is chosen
    backup_cloud: bool = False  # ... and it is a cloud place (rclone remote or sync folder)
    restic_repository: bool = False  # versioned backups are set up (repository + password)
    cloud_sync_folders: tuple[str, ...] = ()  # names such as "OneDrive" found on this PC
    ocr_readers: frozenset[str] = field(default_factory=frozenset)  # "windows_ocr", "tesseract"
    speech_model_ready: bool = False  # the speech model this computer uses is downloaded
    search_runtime_ready: bool = False  # the processor search add-on is installed
    search_model_ready: bool = False  # ... and its multilingual model is downloaded
    big_search_ready: bool = False  # the GPU add-on's BGE-M3 model is on this computer
    scan_models_ready: bool = False  # ... and so are Docling's models
    models_mb: float = 0.0  # space used by downloaded models in the app's models folder
    database: str = "local"  # "local" or "server"
    data_synced_by: str = ""  # the cloud drive that uploads the database folder, if one does
    database_files: str = ""  # which PostgreSQL files run the database
    database_copies: str = ""  # copies of the database folder kept from a switch of those files
    update_copies: str = ""  # copies of the database made before updates changed it
    old_backup_copies: str = ""  # copies at the backup place from before this PC had its folder


@dataclass(frozen=True)
class ModuleStatus:
    key: str
    name: str
    level: Level
    now: str  # what it does on this computer
    why: str = ""  # why it is not at full
    improve: list[str] = field(default_factory=list)  # what would raise it
    addon: str | None = None  # an add-on the Install button can download for this module


# ------------------------------------------------------------------ assessment (pure)
def _device(p: SystemProfile) -> str:
    return "on the graphics card" if p.cuda_ready else "on the processor, slower"


def _has(p: SystemProfile, package: str) -> bool:
    """An AI add-on is usable only when installed and Local AI is switched on."""
    return p.local_ai_on and package in p.packages


def _local_ai(p: SystemProfile) -> bool:
    return p.local_ai_on and p.ollama_running and p.ollama_model_ready


def _switch_on_or(p: SystemProfile, install: str) -> tuple[str, str]:
    if not p.local_ai_on:
        return "Local AI is switched off.", "Switch on Local AI on the AI & GPU Pipeline page."
    return f"{install} is not installed.", f"Install the {install[0].lower() + install[1:]}."


def local_model(p: SystemProfile) -> str:
    """The local AI model this computer uses (vision model only with an 8 GB NVIDIA card)."""
    return pick_local_model(p.nvidia_vram_gb, p.cuda_ready)


def _ollama_steps(p: SystemProfile, button: bool = False) -> tuple[str, str]:
    """(why local AI is not ready, what to do). ``button``: the module has an Install button."""
    model = local_model(p)
    if not p.local_ai_on:
        return "Local AI is switched off.", "Switch on Local AI on the AI & GPU Pipeline page."
    why = (
        "Local AI (Ollama) is not running."
        if not p.ollama_running
        else f"The {model} model is not downloaded."
    )
    if button:
        gb = (OLLAMA_MB + model_mb(model)) / 1000
        return why, (
            f"Click Install to set up local AI (about {gb:.1f} GB: Ollama and the {model} model). "
            "It runs on this computer only."
        )
    if not p.ollama_running:
        return why, f"Install and start Ollama, then download the {model} model."
    return why, f"Download it in Ollama: ollama pull {model}"


def _join(reasons: list[tuple[str, str]]) -> tuple[str, list[str]]:
    return " ".join(r[0] for r in reasons), [r[1] for r in reasons]


READER_LABELS = {
    "windows_ocr": "Windows' built-in text reader",
    "tesseract": "Tesseract",
}


def _missing_models(key: str, name: str, now: str, which: str, mb: int) -> ModuleStatus:
    """Part of the GPU add-on is installed but its model is not: only Install downloads it."""
    return ModuleStatus(
        key,
        name,
        "reduced",
        now,
        f"The GPU add-on's {which} missing.",
        [f"Click Install to download what is missing (about {mb / 1000:.1f} GB)."],
        addon="gpu",
    )


def _reading(p: SystemProfile) -> ModuleStatus:
    status = _scan_reading(p)
    if not _has(p, "docling") or p.scan_models_ready:
        return status
    return _missing_models(
        "reading", status.name, status.now, "scan-reading models are", model_store.SCAN_MB
    )


def _scan_reading(p: SystemProfile) -> ModuleStatus:
    name = "Reading files"
    if _has(p, "docling") and p.scan_models_ready:
        return ModuleStatus(
            "reading",
            name,
            "full",
            f"Text, Word and PDFs; scans and photos read with Docling {_device(p)}.",
        )
    reader = next((r for r in READER_LABELS if r in p.ocr_readers), None)
    if reader:
        return ModuleStatus(
            "reading",
            name,
            "full",
            f"Text, Word and PDFs; scans and photos read with {READER_LABELS[reader]}.",
        )
    install = (
        "Add a Windows language with text recognition (Settings > Time & language > Language)."
        if p.os_name.startswith("Windows")
        else "Install Tesseract (for example `sudo apt install tesseract-ocr` or `brew install tesseract`)."
    )
    return ModuleStatus(
        "reading",
        name,
        "reduced",
        "Text files, Word and PDFs with text. Scans and photos wait, and are read "
        "automatically once a reader is available.",
        "No text reader for scans was found.",
        [install],
    )


def speech_model(p: SystemProfile) -> str:
    return choose_model(p.nvidia_vram_gb is not None, p.ram_gb)


def _media(p: SystemProfile) -> ModuleStatus:
    name = "Audio and video"
    model = speech_model(p)
    if _has(p, "faster_whisper") and p.speech_model_ready:
        where = (
            "on the graphics card, whole files"
            if p.nvidia_vram_gb is not None
            else "on the processor, first 30 minutes of each file"
        )
        return ModuleStatus(
            "media", name, "full", f"Speech is transcribed with the {model} model ({where})."
        )
    not_yet = (
        "Audio and video files are tracked and checked for copies; they wait to be transcribed."
    )
    if not p.local_ai_on:
        why, fix = _switch_on_or(p, "")
        return ModuleStatus("media", name, "off", not_yet, why, [fix])
    size = (0 if p.speech_model_ready else MODEL_MB[model]) + (
        0 if "faster_whisper" in p.packages else PACKAGE_MB
    )
    why = (
        f"The {model} speech model is not downloaded."
        if "faster_whisper" in p.packages
        else "The transcription add-on is not installed."
    )
    return ModuleStatus(
        "media",
        name,
        "off",
        not_yet,
        why,
        [f"Click Install to download it (about {size} MB). Speech stays on this computer."],
        addon="transcription",
    )


def _search(p: SystemProfile) -> ModuleStatus:
    name = "Search"
    big = "Search by meaning with BGE-M3"
    installed = _has(p, "sentence_transformers")
    large = installed and p.big_search_ready
    if large and p.cuda_ready:
        return ModuleStatus("search", name, "full", f"{big} on the graphics card, and by keywords.")
    small = "Search by meaning with a small multilingual model on the processor, and by keywords."
    now = "Keyword search only (file names and text)."
    if installed and p.cuda_ready and not large:  # the card is there for the large model
        current = small if p.search_model_ready else now
        return _missing_models("search", name, current, "search model is", model_store.SEARCH_MB)
    if p.local_ai_on and p.search_model_ready:
        return ModuleStatus("search", name, "full", small)
    if large:
        return ModuleStatus(
            "search", name, "full", f"{big} on the processor (slower), and by keywords."
        )
    if not p.local_ai_on:
        why, fix = _switch_on_or(p, "")
        return ModuleStatus("search", name, "reduced", now, why, [fix])
    size = SMALL_MB + (0 if p.search_runtime_ready else RUNTIME_MB)
    return ModuleStatus(
        "search",
        name,
        "reduced",
        now,
        "No search model is installed.",
        [
            f"Click Install to download a small search model (about {size} MB). It understands "
            "English, Urdu and 90+ other languages, and runs on this computer only."
        ],
        addon="search",
    )


def _sorting(p: SystemProfile) -> ModuleStatus:
    cloud, local = bool(p.cloud_keys), _local_ai(p)
    guess = "quick guess from the file name"
    cloud_text = "cloud AI"
    if "deepseek" in p.cloud_keys and "claude" in p.cloud_keys:
        cloud_text += " (Claude Haiku checks unsure ones)"
    normal = cloud_text if cloud else ("local AI" if local else guess)
    private = "local AI" if local else guess
    split = (
        f"All files: {private}"
        if private == normal
        else f"Normal files: {normal}. Private files: {private}"
    )
    now = (
        f"Your rules first. {split}; private files never go to the cloud. "
        + ("Local AI only suggests; " if local else "")
        + "unsure files wait in the Inbox."
    )
    reasons = []
    if not cloud:
        reasons.append(
            (
                "No cloud AI key.",
                "Add a DeepSeek or Claude API key to .env (used for normal files only).",
            )
        )
    if not local:
        reasons.append(_ollama_steps(p, button=True))
    if not reasons:
        return ModuleStatus("sorting", "Sorting files", "full", now)
    why, improve = _join(reasons)
    addon = "local_ai" if not local and p.local_ai_on else None
    return ModuleStatus("sorting", "Sorting files", "reduced", now, why, improve, addon=addon)


def _duplicates(p: SystemProfile) -> ModuleStatus:
    large = _has(p, "sentence_transformers") and p.big_search_ready
    meaning = large or (p.local_ai_on and p.search_model_ready)
    photos = "imagehash" in p.packages
    claude, local = "claude" in p.cloud_keys, _local_ai(p)
    compare = (
        "Claude Haiku (normal files), then local AI, then a plain summary"
        if claude and local
        else "Claude Haiku (normal files), then a plain summary"
        if claude
        else "local AI, then a plain summary"
        if local
        else "plain summary (no AI)"
    )
    now = (
        f"Exact copies: yes. Similar text: {'by meaning' if meaning else 'by shared words'}. "
        f"Similar photos: {'yes' if photos else 'missing'}. Comparison: {compare}. "
        "Private files are compared on this computer only; list-only folders are not checked."
    )
    reasons: list[tuple[str, str]] = []
    addon: str | None = None
    if not meaning:
        reasons.append(_switch_on_or(p, "Smart search add-on"))
        addon = "search" if p.local_ai_on else None
    if not photos:
        reasons.append(("The similar-photo finder is missing.", "Reinstall the app's packages."))
    if not claude and not local:
        reasons.append(
            (
                "No AI to compare files.",
                "Install local AI (the Sorting files add-on) or add a Claude API key to .env.",
            )
        )
        addon = addon or ("local_ai" if p.local_ai_on else None)
    if not reasons:
        return ModuleStatus("duplicates", "Duplicates", "full", now)
    why, improve = _join(reasons)
    return ModuleStatus("duplicates", "Duplicates", "reduced", now, why, improve, addon=addon)


def _chat(p: SystemProfile) -> ModuleStatus:
    cloud, local = bool(p.cloud_keys), _local_ai(p)
    passages = "best-matching passages (no AI)"
    private = "local AI answers" if local else f"shows the {passages}"
    levels = []
    if "claude" in p.cloud_keys and "deepseek" in p.cloud_keys:
        levels.append("cloud AI (Claude Haiku, then DeepSeek)")
    elif cloud:
        levels.append(
            "cloud AI (Claude Haiku)" if "claude" in p.cloud_keys else "cloud AI (DeepSeek)"
        )
    if local:
        levels.append("local AI")
    levels.append(passages)
    now = f"Private projects: {private}. Other projects: {' | '.join(levels)}."
    reasons = []
    addon: str | None = None
    if not local:
        reasons.append(_ollama_steps(p))
        addon = "local_ai" if p.local_ai_on else None
    if not cloud:
        reasons.append(("No cloud AI key.", "Add a Claude API key to .env."))
    if not reasons:
        return ModuleStatus("chat", "Project chat", "full", now)
    why, improve = _join(reasons)
    return ModuleStatus("chat", "Project chat", "reduced", now, why, improve, addon=addon)


def _expiry(p: SystemProfile) -> ModuleStatus:
    name = "Expiry dates"
    claude, local = "claude" in p.cloud_keys, _local_ai(p)
    ai = (
        "Claude Haiku for normal files | local AI for private files and scans"
        if claude and local
        else "Claude Haiku for normal files (private files and scans are not read by AI)"
        if claude
        else "local AI for private files and scans"
        if local
        else "not available"
    )
    now = f"Dates written in the text: always. AI reading: {ai}."
    reasons: list[tuple[str, str]] = []
    addon: str | None = None
    if not local:
        reasons.append(_ollama_steps(p, button=True))
        addon = "local_ai" if p.local_ai_on else None
    if not claude:
        reasons.append(("No Claude API key.", "Add a Claude API key to .env."))
    if not reasons:
        return ModuleStatus("expiry", name, "full", now)
    why, improve = _join(reasons)
    return ModuleStatus("expiry", name, "reduced", now, why, improve, addon=addon)


def _backups(p: SystemProfile) -> ModuleStatus:
    name = "Backups"
    if not p.backup_target:
        return ModuleStatus(
            "backups",
            name,
            "off",
            "Nothing is backed up yet.",
            "No backup folder is set.",
            ["Choose a backup folder on the Backups page."],
        )
    copier = next((t for t in ("robocopy", "rsync") if t in p.tools), None)
    dump = p.database == "local"
    reasons = []
    if not copier:
        reasons.append(("No copy tool found.", "Install rsync (robocopy comes with Windows)."))
    if not dump:
        reasons.append(("The database cannot be saved.", "Run the database on this PC."))
    history = "restic" in p.tools and p.restic_repository
    if p.backup_cloud and not history:
        return ModuleStatus(
            "backups",
            name,
            "off",
            "Nothing is sent to the cloud place without encryption. A database copy stays on "
            "this computer.",
            "Versioned backups (restic) are not set up.",
            [
                "Set up versioned backups on the Backups page."
                if "restic" in p.tools
                else "Install restic on the Backups page, then set up versioned backups."
            ],
            addon=None if "restic" in p.tools else "restic",
        )
    addon: str | None = None
    if not history:
        addon = None if "restic" in p.tools else "restic"
        reasons.append(
            (
                "Built-in copy keeps only the latest version.",
                "Set up versioned backups on the Backups page."
                if "restic" in p.tools
                else "Install restic for versions and encryption.",
            )
        )
    parts = [
        "database copies" if dump else None,
        "encrypted copies with version history (restic)"
        if history
        else (f"folder copies ({copier}, latest version only)" if copier else None),
    ]
    now = "Makes " + ", ".join(x for x in parts if x) + "." if any(parts) else "Nothing yet."
    if not reasons:
        return ModuleStatus("backups", name, "full", now)
    why, improve = _join(reasons)
    level: Level = "reduced" if copier or dump else "off"
    return ModuleStatus("backups", name, level, now, why, improve, addon=addon)


def _vault(p: SystemProfile) -> ModuleStatus:
    how = "AES-256" + (" or age" if "age" in p.tools else "")
    return ModuleStatus("vault", "Personal vault", "full", f"Encrypts private files with {how}.")


def _cloud(p: SystemProfile) -> ModuleStatus:
    name = "Cloud check and offload"
    if "rclone" in p.tools:
        return ModuleStatus(
            "cloud", name, "full", "Compares files with any rclone cloud and offloads safely."
        )
    fix = "Install rclone and connect your cloud storage with `rclone config`."
    if p.cloud_sync_folders:
        drive = p.cloud_sync_folders[0]
        return ModuleStatus(
            "cloud",
            name,
            "reduced",
            f"Copies to your {drive} folder; {drive} uploads it.",
            "rclone is not installed, so there is no direct cloud check.",
            [fix],
            addon="rclone",
        )
    if "googleapiclient" in p.packages:
        return ModuleStatus(
            "cloud",
            name,
            "reduced",
            "Lists Google Drive files; offloading needs rclone.",
            "rclone is not installed.",
            [fix],
            addon="rclone",
        )
    return ModuleStatus(
        "cloud",
        name,
        "off",
        "Not available.",
        "No cloud connector or cloud drive folder was found.",
        [fix],
        addon="rclone",
    )


def _database(p: SystemProfile) -> ModuleStatus:
    now = {
        "local": "Runs directly on this PC (.solid_runtime/).",
    }.get(p.database, "Uses the PostgreSQL server set in .env.")
    if p.database == "local" and p.database_files:
        now = f"{now} {p.database_files}"
    if p.database_copies:
        now = f"{now} {p.database_copies}"
    if p.update_copies:
        now = f"{now} {p.update_copies}"
    if p.data_synced_by:
        return ModuleStatus(
            "database",
            "Database",
            "reduced",
            now,
            f"Its folder is inside {p.data_synced_by}, which uploads it unencrypted.",
            ["Move it with DATA_DIR: follow 'Move your database' on the Dashboard."],
        )
    return ModuleStatus("database", "Database", "full", now)


MODULES = (
    _reading,
    _media,
    _search,
    _sorting,
    _duplicates,
    _chat,
    _expiry,
    _backups,
    _vault,
    _cloud,
    _database,
)


def assess_modules(profile: SystemProfile) -> list[ModuleStatus]:
    return [module(profile) for module in MODULES]


def graphics_note(p: SystemProfile) -> str:
    if p.nvidia_vram_gb is not None:
        card = f"{p.gpu_name} ({p.nvidia_vram_gb:g} GB)"
        if not p.cuda_ready:
            return f"{card} found, but the GPU add-on (PyTorch with CUDA) is not installed."
        if not p.local_ai_on:
            return f"{card} is not used: Local AI is switched off."
        return f"{card} is used for local AI."
    if p.gpu_name:
        return f"{p.gpu_name} is not used for AI (only NVIDIA cards are supported for now)."
    return "No graphics card found. AI runs on the processor."


# ------------------------------------------------------------------ detection
def _database_mode() -> str:
    if uses_local_database() or pg_binary("pg_ctl") is not None:
        return "local"
    return "server"


def folder_mb(folder: Path) -> float:
    if not folder.is_dir():
        return 0.0
    total = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    return round(total / 1024**2, 1)


def installed_packages() -> frozenset[str]:
    """Add-ons that are installed and usable (the transcriber also needs a matching audio library)."""
    importlib.invalidate_caches()  # an add-on may have been installed while the app runs
    return frozenset(
        name
        for name in OPTIONAL_PACKAGES
        if (package_ready() if name == "faster_whisper" else importlib.util.find_spec(name))
    )


def _detect_local() -> SystemProfile:
    gpu_name, vram = graphics()
    packages = installed_packages()
    return SystemProfile(
        os_name=f"{platform.system()} {platform.release()}",
        cpu_threads=os.cpu_count() or 1,
        ram_gb=ram_gb(),
        gpu_name=gpu_name,
        nvidia_vram_gb=vram,
        cuda_ready=vram is not None and "torch" in packages and cuda_ready(),
        local_ai_on=settings.enable_local_gpu,
        packages=packages,
        tools=frozenset(t for t in OPTIONAL_TOOLS if shutil.which(t)),
        cloud_keys=frozenset(
            name
            for name, key in (
                ("deepseek", settings.deepseek_api_key),
                ("claude", settings.anthropic_api_key),
            )
            if key
        ),
        ocr_readers=frozenset(
            name
            for name, found in (
                ("windows_ocr", windows_ocr_available(refresh=True)),
                ("tesseract", tesseract_available()),
            )
            if found
        ),
        speech_model_ready=model_ready(choose_model(vram is not None, ram_gb())),
        search_runtime_ready=runtime_ready(),
        search_model_ready=small_model_ready(),
        big_search_ready="sentence_transformers" in packages and model_store.search_ready(),
        scan_models_ready="docling" in packages and model_store.scan_ready(),
        models_mb=folder_mb(Path(settings.models_dir)),
        backup_target=bool(settings.backup_target_dir),
        backup_cloud=bool(settings.backup_target_dir)
        and backup_facts.get().is_cloud_target(settings.backup_target_dir or ""),
        restic_repository=backup_facts.get().restic_is_set_up(),
        cloud_sync_folders=tuple(f["name"] for f in detect_cloud_sync_folders()),
        database=_database_mode(),
        data_synced_by=_data_synced_by(),
        database_files=_database_files(),
        database_copies=_database_copies(),
        update_copies=_update_copies(),
    )


def _data_synced_by() -> str:
    if _database_mode() != "local":
        return ""
    return cloud_folder_name(data_root(), detect_cloud_sync_folders()) or ""


def _database_files() -> str:
    if _database_mode() != "local":
        return ""
    running = pg_binary("pg_ctl")
    if running and running == pinned_pg_binary("pg_ctl"):
        return f"Database files: PostgreSQL {PG_FILES_VERSION}, pgvector {PGVECTOR_VERSION}."
    return "Database files: the earlier ones, from the pgserver package."


def _database_copies() -> str:
    """Where the copies made before a change of database files are, so they can be deleted."""
    kept = [f"{folder} ({folder_mb(folder):g} MB)" for folder in database_copy_folders()]
    if not kept:
        return ""
    return (
        f"A copy of the database from before the new files is kept in {', '.join(kept)}. "
        "It holds your data; delete it yourself once you are happy."
    )


def _update_copies() -> str:
    kept = update_copies()
    if not kept:
        return ""
    size = sum(copy.stat().st_size for copy in kept) / 1024**2
    return (
        f"Copies of your database from before updates ({size:.1f} MB) are kept in "
        f"{update_copies_dir()}. They hold your data; the app keeps the newest three."
    )


async def _backup_place() -> str | None:
    """The chosen backup place (Backups page setting, else .env); None when unset or no database."""
    try:
        async with AsyncSessionLocal() as db:
            return await get_backup_target(db)
    except Exception:
        return (settings.backup_target_dir or "").strip() or None


async def _old_backup_copies() -> str:
    old_copies = backup_facts.get().old_copies  # an empty link is an error, not "none"
    try:
        folders = await old_copies()
    except Exception as exc:  # no database, or the drive is not there
        logger.debug("Old backup copies not looked up: %s", exc)
        return ""
    if not folders:
        return ""
    return (
        f"Copies made before each computer had its own folder are in: {', '.join(folders)}. They "
        "are kept as they are, can still be restored from and are no longer pruned. The first "
        "plain copy into this computer's own folder is a full one and needs free space for all "
        "of it. Remove the earlier copies by hand only after every computer that uses this place "
        "is updated and has a new backup that passed its restore test."
    )


async def _ollama_state(model: str) -> tuple[bool, bool]:
    """(running, the given model is downloaded). Asks the local Ollama only."""
    try:
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            resp = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            resp.raise_for_status()
            return True, local_ai.runs_here(resp.json(), model)
    except Exception:
        return False, False


async def detect_profile() -> SystemProfile:
    profile = await asyncio.to_thread(_detect_local)
    running, model = await _ollama_state(local_model(profile))
    place = await _backup_place()
    cloud = bool(place) and await asyncio.to_thread(backup_facts.get().is_cloud_target, place or "")
    return replace(
        profile,
        ollama_running=running,
        ollama_model_ready=model,
        old_backup_copies=await _old_backup_copies() if place else "",
        backup_target=bool(place),
        backup_cloud=cloud,
    )


# ------------------------------------------------------------------ cached report
_cache: dict[str, Any] = {}  # "at": monotonic time, "report": the last report
_lock = asyncio.Lock()


def build_recommendations(p: SystemProfile) -> list[dict[str, Any]]:
    """Tailored, non-nagging next steps for this exact computer's hardware and config."""
    recs: list[dict[str, Any]] = []
    if refused := local_ai.refused_reason(local_model(p)):
        fix = (
            "Remove that model in Ollama."
            if refused == local_ai.CLOUD_COPY
            else "Correct or remove that line in .env, then start the app again."
        )
        recs.append(
            {
                "id": "local_ai_refused",
                "title": "Local AI is off",
                "detail": (
                    f"{refused[0].upper()}{refused[1:]}. Private files are read without it. {fix}"
                ),
                "addon": None,
                "tab": "system",
            }
        )
    if p.data_synced_by:
        recs.append(
            {
                "id": "database_synced",
                "title": f"Move your database out of {p.data_synced_by}",
                "detail": (
                    f"{p.data_synced_by} uploads the database unencrypted. Close the app and move "
                    "it with DATA_DIR ('Move your database' on the Dashboard)."
                ),
                "addon": None,
                "tab": "system",
            }
        )
    if p.local_ai_on and p.nvidia_vram_gb is not None and not p.cuda_ready:
        card = p.gpu_name or "NVIDIA GPU"
        recs.append(
            {
                "id": "gpu",
                "title": f"Enable {card} acceleration",
                "detail": (
                    f"Detected {card} ({p.nvidia_vram_gb:g} GB VRAM). Install the optional GPU add-on "
                    "to run embeddings, scan OCR, and speech on your graphics card."
                ),
                "addon": "gpu",
                "tab": "system",
            }
        )
    elif p.local_ai_on and not (
        p.search_model_ready
        or ("sentence_transformers" in p.packages and (p.big_search_ready or p.cuda_ready))
    ):
        recs.append(
            {
                "id": "search",
                "title": "Enable Smart Search on this PC",
                "detail": (
                    "Install the lightweight processor search model (~160 MB) to search files "
                    "by meaning in 90+ languages. Runs 100% locally."
                ),
                "addon": "search",
                "tab": "system",
            }
        )
    if not p.cloud_keys:
        recs.append(
            {
                "id": "api_keys",
                "title": "Add cloud AI keys (optional)",
                "detail": (
                    "Add your Anthropic (Claude) and/or DeepSeek keys on the AI & GPU Pipeline "
                    "page (or in .env) to enable cloud sorting, project chat, and expiry checks "
                    "on non-private files."
                ),
                "addon": None,
                "tab": "gpu",
            }
        )
    if not p.backup_target:
        recs.append(
            {
                "id": "backups",
                "title": "Choose a backup folder",
                "detail": (
                    "Backups stay off until you choose a destination drive or folder on the Backups page."
                ),
                "addon": None,
                "tab": "backups",
            }
        )
    if p.old_backup_copies:
        recs.append(
            {
                "id": "old_backup_copies",
                "title": "Earlier backup copies are still in the backup folder",
                "detail": p.old_backup_copies,
                "addon": None,
                "tab": "backups",
            }
        )
    return recs


def build_report(profile: SystemProfile) -> dict[str, Any]:
    return {
        "checked_at": datetime.now(UTC).isoformat(),
        "computer": {
            "os": profile.os_name,
            "cpu_threads": profile.cpu_threads,
            "ram_gb": profile.ram_gb,
            "graphics": profile.gpu_name,
            "graphics_note": graphics_note(profile),
            "local_ai_on": profile.local_ai_on,
            "nvidia_gpu": profile.nvidia_vram_gb is not None,
            "nvidia_vram_gb": profile.nvidia_vram_gb,
            "cuda_ready": profile.cuda_ready,
            "gpu_addon_recommended": bool(
                profile.local_ai_on
                and profile.nvidia_vram_gb is not None
                and not profile.cuda_ready
            ),
        },
        "models": {"folder": settings.models_dir, "size_mb": profile.models_mb},
        "found": [
            *(
                {"label": label, "found": n in profile.packages}
                for n, label in OPTIONAL_PACKAGES.items()
            ),
            *({"label": label, "found": n in profile.tools} for n, label in OPTIONAL_TOOLS.items()),
            {
                "label": f"Local AI model ({local_model(profile)})",
                "found": profile.ollama_model_ready,
            },
            {"label": "DeepSeek API key", "found": "deepseek" in profile.cloud_keys},
            {"label": "Claude API key", "found": "claude" in profile.cloud_keys},
            {"label": "Backup folder", "found": profile.backup_target},
            *(
                {"label": label, "found": name in profile.ocr_readers}
                for name, label in READER_LABELS.items()
            ),
        ],
        "modules": [asdict(m) for m in assess_modules(profile)],
        "recommendations": build_recommendations(profile),
    }


# The report's entry -> the feature whose switch covers it.
SWITCH_OF = {
    "search": "search",
    "sorting": "sorting",
    "duplicates": "duplicates",
    "chat": "chat",
    "expiry": "expiry-dates",
    "backups": "backups",
    "vault": "vault",
    "cloud": "cloud-storage",
}


def with_switched_off(report: dict[str, Any], off: set[str] | None) -> dict[str, Any]:
    """The report while features are off. `off` is None when the on/off list cannot be read:
    everything that can be switched off is then paused.
    """

    def covered(key: str) -> bool:
        return key in SWITCH_OF and (off is None or SWITCH_OF[key] in off)

    def state(module: dict[str, Any]) -> dict[str, Any]:
        key = module["key"]
        if not covered(key):
            return module
        if off is None:
            now = "Paused."
            why = "The on/off list could not be read."
            step = "Open Features and switch it on."
        else:
            now = "Backups are off." if key == "backups" else "Switched off in this app."
            why = f"{module['name']} is switched off in this app."
            step = "Switch it on under Features."
        if key == "vault":
            now += " Sealed files can still be unlocked and opened."
        return {**module, "level": "off", "now": now, "why": why, "improve": [step], "addon": None}

    return {
        **report,
        "modules": [state(m) for m in report["modules"]],
        # no advice about a feature that is not running
        "recommendations": [r for r in report["recommendations"] if not covered(r["id"])],
    }


async def get_system_check(refresh: bool = False) -> dict[str, Any]:
    """The cached report; checks the computer again when asked or after a few minutes."""
    async with _lock:
        if refresh or not _cache or time.monotonic() - _cache["at"] > CACHE_SECONDS:
            report = build_report(await detect_profile())
            _cache.update(at=time.monotonic(), report=report)
        return _cache["report"]
