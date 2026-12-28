from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

AuditMode = Literal["similar_videos", "broken_files", "bad_extensions"]

_SUBCOMMAND_BY_MODE: dict[AuditMode, str] = {
    "similar_videos": "video",
    "broken_files": "broken",
    "bad_extensions": "ext2",
}


def detect_cli_audit_tools() -> dict[str, bool]:
    """Report availability of optional external Rust/Go audit CLIs."""
    return {
        "czkawka_cli": shutil.which("czkawka_cli") is not None,
    }


def parse_czkawka_similar_videos(raw_json: str) -> list[dict[str, Any]]:
    """Parse `czkawka_cli video -C <file>` JSON clusters into normalized groups."""
    if not raw_json.strip():
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    findings: list[dict[str, Any]] = []
    for cluster in data:
        if not isinstance(cluster, list) or len(cluster) < 2:
            continue
        members = [
            {
                "path": item.get("path", ""),
                "size": item.get("size", 0),
                "modified_date": item.get("modified_date"),
            }
            for item in cluster
            if isinstance(item, dict)
        ]
        if len(members) >= 2:
            findings.append({"kind": "similar_video_cluster", "members": members})
    return findings


def parse_czkawka_broken_files(raw_json: str) -> list[dict[str, Any]]:
    """Parse `czkawka_cli broken -C <file>` JSON output into normalized findings."""
    if not raw_json.strip():
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    findings: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and item.get("path"):
            findings.append(
                {
                    "kind": "broken_file",
                    "path": item["path"],
                    "size": item.get("size", 0),
                    "error": item.get("error_string")
                    or item.get("type_of_file")
                    or "Corrupt or unreadable",
                }
            )
    return findings


def parse_czkawka_bad_extensions(raw_json: str) -> list[dict[str, Any]]:
    """Parse `czkawka_cli ext2 -C <file>` JSON output into normalized findings."""
    if not raw_json.strip():
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    findings: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and item.get("path"):
            findings.append(
                {
                    "kind": "bad_extension",
                    "path": item["path"],
                    "current_extension": item.get("current_extension", ""),
                    "proper_extensions": item.get("proper_extensions_group", ""),
                }
            )
    return findings


_PARSERS = {
    "similar_videos": parse_czkawka_similar_videos,
    "broken_files": parse_czkawka_broken_files,
    "bad_extensions": parse_czkawka_bad_extensions,
}


def run_czkawka_audit(
    directories: Sequence[str | Path],
    *,
    mode: AuditMode = "broken_files",
    timeout: int = 300,
) -> dict[str, Any]:
    """Run a strictly read-only czkawka_cli audit (feature-gated via shutil.which)."""
    if shutil.which("czkawka_cli") is None:
        return {
            "status": "unavailable",
            "available": False,
            "mode": mode,
            "count": 0,
            "findings": [],
            "reason": "czkawka_cli is not installed on PATH.",
        }

    existing_dirs = [
        str(Path(d).expanduser().resolve()) for d in directories if Path(d).expanduser().is_dir()
    ]
    if not existing_dirs:
        return {
            "status": "skipped",
            "available": True,
            "mode": mode,
            "count": 0,
            "findings": [],
            "reason": "No existing watched directories to audit.",
        }

    subcmd = _SUBCOMMAND_BY_MODE[mode]
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_json = Path(tmp_dir) / f"czkawka_{mode}.json"
        cmd = ["czkawka_cli", subcmd, "-d", *existing_dirs, "-C", str(out_json)]
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
        raw = out_json.read_text(encoding="utf-8") if out_json.exists() else ""

    findings = _PARSERS[mode](raw)
    if proc.returncode != 0 and not findings:
        return {
            "status": "failed",
            "available": True,
            "mode": mode,
            "count": 0,
            "findings": [],
            "reason": proc.stderr.strip() or f"czkawka_cli exited with code {proc.returncode}",
        }

    return {
        "status": "ok",
        "available": True,
        "mode": mode,
        "count": len(findings),
        "findings": findings,
    }
