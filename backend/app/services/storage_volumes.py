"""Drives & Fleet: detect local/removable drives and cloud remotes, keep a cached index of
offline drives, verify stored SHA-256 hashes per drive, and safely eject removable drives."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import string
import subprocess
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_cloud import CloudReconciliationRecord, CloudRemoteItem, CloudSyncState
from app.db.models_incidents import IncidentSeverity
from app.db.models_system import StorageVolume, VolumeKind
from app.services import cloud_trust, rclone
from app.services.event_bus import publish_event
from app.services.folder_guard import switch_on_refusal
from app.services.hashing import compute_sha256
from app.services.incidents import record_incident

NOT_THERE = (AssetStatus.QUARANTINED, AssetStatus.MISSING, AssetStatus.ARCHIVED)
logger = logging.getLogger("solid_engine.volumes")

IS_WINDOWS = platform.system() == "Windows"
_DRIVE_REMOVABLE = 2  # Win32 GetDriveTypeW constants
_DRIVE_FIXED = 3


class VolumeActionError(RuntimeError):
    """A drive action cannot be performed (wrong kind, offline, unsupported OS...)."""


@dataclass
class DetectedVolume:
    mount_point: str
    label: str
    kind: VolumeKind
    fs_type: str | None
    total_bytes: int | None
    used_bytes: int | None


def normalize_mount(path: str) -> str:
    """Canonical mount key: 'C:\\' on Windows, '/mnt/x' on POSIX, 'gdrive:' for rclone."""
    if IS_WINDOWS and len(path) >= 2 and path[1] == ":":
        return path[0].upper() + ":\\"
    return path.rstrip("/") or "/"


def volume_for_path(path: str, mount_points: list[str]) -> str | None:
    """Longest mount point that contains `path` (case-insensitive on Windows)."""
    key = path.lower() if IS_WINDOWS else path
    best: str | None = None
    for mp in mount_points:
        cand = mp.lower() if IS_WINDOWS else mp
        prefix = cand if cand.endswith(("\\", "/")) else cand + os.sep
        if (key == cand or key.startswith(prefix)) and (best is None or len(mp) > len(best)):
            best = mp
    return best


def _win_volume_info(root: str) -> tuple[int, str, str | None]:
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    drive_type = int(kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)))
    label_buf = ctypes.create_unicode_buffer(261)
    fs_buf = ctypes.create_unicode_buffer(261)
    ok = kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), label_buf, 261, None, None, None, fs_buf, 261
    )
    return drive_type, (label_buf.value if ok else ""), (fs_buf.value if ok else None)


def drive_volume_serial(path: str | Path) -> str | None:
    """Windows volume serial (hex) of the drive holding the path; None elsewhere or on error."""
    if not IS_WINDOWS:
        return None
    import ctypes

    anchor = Path(path).anchor or str(path)[:3]
    if not anchor:
        return None
    serial = ctypes.c_ulong(0)
    try:
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(anchor), None, 0, ctypes.byref(serial), None, None, None, 0
        )
    except OSError:
        return None
    return f"{serial.value:08X}" if ok else None


def drive_identity(path: str | Path) -> tuple[str | None, str | None]:
    """The label and serial of the disk holding the path; (None, None) where not known."""
    serial = drive_volume_serial(path)
    if serial is None:
        return None, None
    anchor = Path(path).anchor or str(path)[:3]
    try:
        label = _win_volume_info(anchor)[1]
    except OSError:
        label = ""
    return label or anchor, serial


def _posix_mount_of(path: Path) -> str:
    p = path.resolve()
    while not os.path.ismount(p) and p != p.parent:
        p = p.parent
    return str(p)


def detect_local_volumes(extra_paths: list[str] | None = None) -> list[DetectedVolume]:
    """Enumerate connected local drives (all drive letters on Windows; root + watched mounts on POSIX)."""
    found: list[DetectedVolume] = []
    if IS_WINDOWS:
        roots = (
            list(os.listdrives())
            if hasattr(os, "listdrives")
            else [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
        )
        for root in roots:
            try:
                drive_type, label, fs_type = _win_volume_info(root)
            except Exception:
                drive_type, label, fs_type = _DRIVE_FIXED, "", None
            if drive_type not in (_DRIVE_REMOVABLE, _DRIVE_FIXED):
                continue  # skip optical, network and RAM drives
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue  # empty card reader slot, locked BitLocker volume, ...
            found.append(
                DetectedVolume(
                    mount_point=normalize_mount(root),
                    label=label or f"Local Disk ({root[:2]})",
                    kind=VolumeKind.REMOVABLE
                    if drive_type == _DRIVE_REMOVABLE
                    else VolumeKind.FIXED,
                    fs_type=fs_type,
                    total_bytes=usage.total,
                    used_bytes=usage.used,
                )
            )
        return found

    mounts = {"/"}
    for raw in extra_paths or []:
        if Path(raw).exists():
            mounts.add(_posix_mount_of(Path(raw)))
    for mp in sorted(mounts):
        try:
            usage = shutil.disk_usage(mp)
        except OSError:
            continue
        removable = mp.startswith(("/media/", "/run/media/", "/Volumes/"))
        found.append(
            DetectedVolume(
                mount_point=normalize_mount(mp),
                label=Path(mp).name or "Root",
                kind=VolumeKind.REMOVABLE if removable else VolumeKind.FIXED,
                fs_type=None,
                total_bytes=usage.total,
                used_bytes=usage.used,
            )
        )
    return found


def rclone_about(remote_name: str) -> tuple[int | None, int | None]:
    """Best-effort (total, used) bytes for an rclone remote; (None, None) when unavailable."""
    if shutil.which("rclone") is None:
        return None, None
    try:
        proc = rclone.about(remote_name)
        if proc.returncode != 0:
            return None, None
        data = json.loads(proc.stdout or "{}")
        return data.get("total"), data.get("used")
    except Exception:
        return None, None


async def refresh_storage_volumes(
    db: AsyncSession, *, query_cloud_quota: bool = True
) -> list[StorageVolume]:
    """Re-detect drives and remotes; drives not present now are kept and marked offline."""
    now = datetime.now(UTC)
    root_paths = list((await db.scalars(select(WatchedRoot.root_path))).all())
    detected = await asyncio.to_thread(detect_local_volumes, root_paths)
    existing = {v.mount_point: v for v in (await db.scalars(select(StorageVolume))).all()}

    seen: set[str] = set()
    for d in detected:
        seen.add(d.mount_point)
        vol = existing.get(d.mount_point)
        if vol is None:
            vol = StorageVolume(mount_point=d.mount_point, kind=d.kind)
            db.add(vol)
            existing[d.mount_point] = vol
        vol.label, vol.kind, vol.fs_type = d.label, d.kind, d.fs_type
        vol.total_bytes, vol.used_bytes = d.total_bytes, d.used_bytes
        vol.is_online, vol.last_seen_at = True, now
        vol.serial = await asyncio.to_thread(drive_volume_serial, d.mount_point)

    # Drives that hold watched roots but are unplugged right now still get a (cached) entry.
    mounts = list(existing)
    for rp in root_paths:
        if volume_for_path(rp, mounts) is None:
            mp = normalize_mount(Path(rp).anchor if IS_WINDOWS else _posix_mount_of(Path(rp)))
            if mp not in existing:
                vol = StorageVolume(
                    mount_point=mp, label=mp, kind=VolumeKind.REMOVABLE, is_online=False
                )
                db.add(vol)
                existing[mp] = vol
                mounts.append(mp)

    for mp, vol in existing.items():
        if vol.kind != VolumeKind.CLOUD and mp not in seen:
            vol.is_online = False

    # Cloud remotes come from the cloud reconciliation index.
    rclone_ok = shutil.which("rclone") is not None
    cloud_rows = (
        await db.execute(
            select(
                CloudRemoteItem.remote_name,
                func.coalesce(func.sum(CloudRemoteItem.size_bytes), 0),
                func.max(CloudRemoteItem.last_indexed_at),
            ).group_by(CloudRemoteItem.remote_name)
        )
    ).all()
    clouds: dict[str, tuple[int, datetime | None]] = {}
    for typed, size, when in cloud_rows:  # "gdrive" and "gdrive:" are one cloud
        name = cloud_trust.clean_remote(typed)
        held, last = clouds.get(name, (0, None))
        clouds[name] = (held + int(size), max(filter(None, [last, when]), default=None))
    for remote_name, (indexed_bytes, last_indexed) in clouds.items():
        mp = f"{remote_name}:"
        vol = existing.get(mp)
        if vol is None:
            vol = StorageVolume(mount_point=mp, label=remote_name, kind=VolumeKind.CLOUD)
            db.add(vol)
            existing[mp] = vol
        total, used = (None, None)
        if query_cloud_quota and rclone_ok:
            total, used = await asyncio.to_thread(rclone_about, remote_name)
        vol.total_bytes = total
        vol.used_bytes = used if used is not None else int(indexed_bytes)
        vol.fs_type = "rclone remote"
        vol.is_online = rclone_ok
        vol.last_seen_at = last_indexed

    await db.commit()
    return sorted(existing.values(), key=lambda v: (v.kind == VolumeKind.CLOUD, v.mount_point))


async def _roots_on_volume(db: AsyncSession, vol: StorageVolume) -> list[WatchedRoot]:
    mounts = list((await db.scalars(select(StorageVolume.mount_point))).all())
    roots = (await db.scalars(select(WatchedRoot).order_by(WatchedRoot.root_path))).all()
    return [r for r in roots if volume_for_path(r.root_path, mounts) == vol.mount_point]


async def volume_detail(db: AsyncSession, vol: StorageVolume) -> dict[str, Any]:
    """Watched roots on this drive with indexed file counts/sizes and cloud mirror parity."""
    if vol.kind == VolumeKind.CLOUD:
        remote = vol.mount_point.rstrip(":")
        states = (
            await db.execute(
                select(CloudReconciliationRecord.state, func.count())
                .where(cloud_trust.same_cloud(CloudReconciliationRecord.remote_name, remote))
                .group_by(CloudReconciliationRecord.state)
            )
        ).all()
        files = await db.scalar(
            select(func.count())
            .select_from(CloudRemoteItem)
            .where(cloud_trust.same_cloud(CloudRemoteItem.remote_name, remote))
        )
        return {
            "roots": [],
            "cloud_files": int(files or 0),
            "parity": {state.value: int(n) for state, n in states},
        }

    roots = await _roots_on_volume(db, vol)
    root_ids = [r.id for r in roots]
    stats: dict[uuid.UUID, tuple[int, int]] = {}
    synced: dict[uuid.UUID, int] = {}
    if root_ids:
        live = Asset.status.notin_(NOT_THERE)
        for root_id, n, size in (
            await db.execute(
                select(Asset.root_id, func.count(), func.coalesce(func.sum(Asset.size_bytes), 0))
                .where(Asset.root_id.in_(root_ids), live)
                .group_by(Asset.root_id)
            )
        ).all():
            stats[root_id] = (int(n), int(size))
        for root_id, n in (
            await db.execute(
                select(Asset.root_id, func.count())
                .join(CloudReconciliationRecord, CloudReconciliationRecord.asset_id == Asset.id)
                .where(
                    Asset.root_id.in_(root_ids),
                    CloudReconciliationRecord.state == CloudSyncState.SYNCED_VERIFIED,
                )
                .group_by(Asset.root_id)
            )
        ).all():
            synced[root_id] = int(n)

    return {
        "roots": [
            {
                "id": str(r.id),
                "name": r.name,
                "root_path": r.root_path,
                "enabled": r.enabled,
                "local_only": r.local_only,
                "files": stats.get(r.id, (0, 0))[0],
                "size_bytes": stats.get(r.id, (0, 0))[1],
                "cloud_verified_files": synced.get(r.id, 0),
                "last_reconciled_at": r.last_reconciled_at.isoformat()
                if r.last_reconciled_at
                else None,
            }
            for r in roots
        ]
    }


def classify_hash_check(
    asset: Asset, current_sha: str | None, current_mtime: datetime | None
) -> str:
    """'ok' | 'changed' (edited since indexing) | 'corrupt' (same timestamp, different bytes)."""
    if current_sha is None:
        return "missing"
    if current_sha == asset.sha256:
        return "ok"
    if asset.file_modified_at and current_mtime and current_mtime > asset.file_modified_at:
        return "changed"
    return "corrupt"


async def _save_baseline(db: AsyncSession, asset: Asset, sha256: str) -> bool:
    """Store a first hash, saved at once, unless the row changed since the check read it.

    A check can take hours. The file's change time stays: recording a hash is not a change.
    """
    saved = await db.scalar(
        update(Asset)
        .where(
            Asset.id == asset.id,
            Asset.full_path == asset.full_path,
            Asset.size_bytes == asset.size_bytes,
            Asset.file_modified_at == asset.file_modified_at,
        )
        .values(sha256=sha256, updated_at=Asset.updated_at)
        .returning(Asset.id)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return saved is not None


async def verify_volume(db: AsyncSession, volume_id: uuid.UUID) -> dict[str, Any]:
    """Re-hash every indexed file on a drive and compare it with the stored SHA-256.

    Files on the drive are only read. Silent corruption raises an incident.
    """
    vol = await db.get(StorageVolume, volume_id)
    if vol is None:
        raise VolumeActionError("Drive not found.")
    if vol.kind == VolumeKind.CLOUD or not vol.is_online:
        raise VolumeActionError("Only connected local drives can be verified.")

    roots = await _roots_on_volume(db, vol)
    counts = {"ok": 0, "changed": 0, "corrupt": 0, "missing": 0, "baselined": 0}
    corrupt_paths: list[str] = []
    if roots:
        assets = (
            await db.scalars(
                select(Asset).where(
                    Asset.root_id.in_([r.id for r in roots]),
                    Asset.status.notin_(NOT_THERE),
                )
            )
        ).all()
        for asset in assets:
            path = Path(asset.full_path)
            sha = await asyncio.to_thread(compute_sha256, path) if path.exists() else None
            mtime = (
                datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) if sha is not None else None
            )
            if asset.sha256 is None:
                # First sweep: record a baseline hash, but only for files untouched since indexing.
                if sha is not None and mtime == asset.file_modified_at:
                    saved = await _save_baseline(db, asset, sha)
                    counts["baselined" if saved else "changed"] += 1
                else:
                    counts["missing" if sha is None else "changed"] += 1
                continue
            result = classify_hash_check(asset, sha, mtime)
            counts[result] += 1
            if result == "corrupt":
                corrupt_paths.append(asset.full_path)

    report = {
        **counts,
        "checked_at": datetime.now(UTC).isoformat(),
        "corrupt_paths": corrupt_paths[:50],
    }
    vol.last_verify = report
    db.add(
        AuditLog(
            action_type="VOLUME_VERIFY",
            source_path=vol.mount_point,
            dest_path=vol.mount_point,
            details=report,
            reversible=False,
        )
    )
    await db.commit()

    if corrupt_paths:
        await record_incident(
            service="volumes",
            severity=IncidentSeverity.CRITICAL,
            error_code="SHA256_MISMATCH",
            message=f"{len(corrupt_paths)} file(s) on {vol.mount_point} changed bytes without a newer timestamp.",
            context={"volume": vol.mount_point, "paths": corrupt_paths[:20]},
        )
    await publish_event(
        "VOLUME_VERIFIED",
        f"Verified {vol.label or vol.mount_point}",
        f"{counts['ok']} ok · {counts['baselined']} baselined · {counts['changed']} edited · "
        f"{counts['corrupt']} corrupt · {counts['missing']} missing",
        severity="error" if corrupt_paths else "success",
    )
    return report


def _eject_windows_drive(mount_point: str) -> tuple[bool, str]:
    letter = mount_point[:2]
    script = (
        "$ErrorActionPreference='Stop';"
        f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{letter}').InvokeVerb('Eject');"
        "Start-Sleep -Seconds 2;"
        f"if (Test-Path '{letter}\\') {{ exit 3 }}"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode == 0:
        return True, "Drive ejected. It is safe to unplug."
    if proc.returncode == 3:
        return False, "Windows did not eject the drive. Close any program using it and try again."
    return False, (proc.stderr or proc.stdout or "Eject failed.").strip()[:300]


async def safe_eject_volume(db: AsyncSession, volume_id: uuid.UUID) -> dict[str, Any]:
    """Pause watching on the drive, then ask the OS to eject it. Roots stay paused until reconnect."""
    vol = await db.get(StorageVolume, volume_id)
    if vol is None:
        raise VolumeActionError("Drive not found.")
    if vol.kind != VolumeKind.REMOVABLE or not vol.is_online:
        raise VolumeActionError("Only connected removable drives can be ejected.")
    if not IS_WINDOWS:
        raise VolumeActionError(
            "Safe eject is only supported on Windows; unmount the drive from your OS."
        )

    paused: list[str] = []
    for root in await _roots_on_volume(db, vol):
        if root.enabled:
            root.enabled = False
            paused.append(str(root.id))
    vol.paused_root_ids = sorted(set(vol.paused_root_ids or []) | set(paused))
    await db.commit()

    ok, message = await asyncio.to_thread(_eject_windows_drive, vol.mount_point)
    if ok:
        vol.is_online = False
        vol.last_seen_at = datetime.now(UTC)
        await db.commit()
        await publish_event(
            "VOLUME_EJECTED", f"{vol.label or vol.mount_point} ejected", message, severity="info"
        )
    elif vol.paused_root_ids:
        message += " Its watched folders stay paused until you press Resume watching."
    return {"ejected": ok, "message": message, "paused_roots": paused}


async def reconnect_volume(db: AsyncSession, volume_id: uuid.UUID) -> dict[str, Any]:
    """Re-detect drives; if this one is back, resume the roots paused by a safe eject."""
    vol = await db.get(StorageVolume, volume_id)
    if vol is None:
        raise VolumeActionError("Drive not found.")
    await refresh_storage_volumes(db, query_cloud_quota=False)
    await db.refresh(vol)
    if not vol.is_online:
        return {"online": False, "resumed_roots": [], "message": "Drive is still not connected."}

    resumed: list[str] = []
    stayed_off: list[str] = []
    for rid in vol.paused_root_ids or []:
        root = await db.get(WatchedRoot, uuid.UUID(rid))
        if root is not None and not root.enabled:
            if why := await switch_on_refusal(db, Path(root.root_path)):
                stayed_off.append(f"'{root.name}' stays off: {why}.")
                continue
            root.enabled = True
            resumed.append(rid)
    vol.paused_root_ids = []
    await db.commit()
    await publish_event(
        "VOLUME_MOUNTED",
        f"{vol.label or vol.mount_point} reconnected",
        " ".join([f"{len(resumed)} watched folder(s) resumed", *stayed_off]),
        severity="warning" if stayed_off else "success",
    )
    message = " ".join(["Drive is connected.", *stayed_off])
    return {"online": True, "resumed_roots": resumed, "message": message}


def serialize_volume(vol: StorageVolume) -> dict[str, Any]:
    return {
        "id": str(vol.id),
        "mount_point": vol.mount_point,
        "label": vol.label,
        "kind": vol.kind.value,
        "fs_type": vol.fs_type,
        "total_bytes": vol.total_bytes,
        "used_bytes": vol.used_bytes,
        "is_online": vol.is_online,
        "last_seen_at": vol.last_seen_at.isoformat() if vol.last_seen_at else None,
        "paused_root_ids": vol.paused_root_ids or [],
        "last_verify": vol.last_verify or {},
    }
