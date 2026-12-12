from __future__ import annotations

import base64
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset
from app.db.models_expiry import ExpiryStatus, TrackedExpiry
from app.services.extractors import IMAGE_EXTENSIONS
from app.workers.gpu_service import gpu_manager

logger = logging.getLogger("solid_engine.expiry")

EXPIRY_CONTEXT_RE = re.compile(
    r"(?:date\s+of\s+expiry|expiry\s+date|expires\s+on|valid\s+until|valid\s+thru|"
    r"expiration\s+date|renewal\s+date|policy\s+end|warranty\s+ends?)\s*[:\-]?\s*"
    r"([0-9]{4}[\-/][0-9]{1,2}[\-/][0-9]{1,2}|"
    r"[0-9]{1,2}[\-/\.][0-9]{1,2}[\-/\.][0-9]{2,4}|"
    r"[0-9]{1,2}\s+[A-Za-z]{3,9}\s+[0-9]{4}|"
    r"[A-Za-z]{3,9}\s+[0-9]{1,2},?\s+[0-9]{4})",
    re.IGNORECASE,
)

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d-%m-%y",
    "%d/%m/%y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%B %d, %Y",
)

DOC_TYPE_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("PASSPORT", ("passport",)),
    ("NATIONAL_ID", ("cnic", "nadra", "national id", "nicop", "identity card")),
    ("DRIVERS_LICENSE", ("driving license", "driver's license", "drivers license")),
    ("INSURANCE", ("insurance", "policy", "health plan", "coverage")),
    ("WARRANTY", ("warranty", "applecare", "guarantee")),
    ("LEASE", ("lease", "tenancy", "rental agreement")),
    ("DOMAIN_LICENSE", ("domain", "ssl", "certificate", "subscription", "license key")),
]


def parse_date_string(raw: str) -> date | None:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def infer_document_type(filename: str, text: str) -> str:
    haystack = f"{filename} {text[:1500]}".lower()
    for doc_type, terms in DOC_TYPE_HINTS:
        if any(t in haystack for t in terms):
            return doc_type
    return "OTHER"


def classify_urgency(days_remaining: int) -> str:
    if days_remaining < 0:
        return "EXPIRED"
    if days_remaining <= 7:
        return "CRITICAL"
    if days_remaining <= 30:
        return "URGENT"
    if days_remaining <= 90:
        return "UPCOMING"
    return "OK"


def extract_expiry_regex(filename: str, text: str) -> dict[str, Any] | None:
    """Fast deterministic local extraction of expiry/renewal dates from document text."""
    match = EXPIRY_CONTEXT_RE.search(text or "")
    if not match:
        return None
    parsed = parse_date_string(match.group(1))
    if not parsed:
        return None
    return {
        "document_type": infer_document_type(filename, text),
        "expires_on": parsed,
        "snippet": match.group(0)[:200],
    }


async def extract_expiry_local_vlm(asset: Asset) -> dict[str, Any] | None:
    """100% local RTX 3070 Ti VLM fallback for scanned IDs/passports (never touches cloud APIs)."""
    prompt = (
        "Extract the document expiration or renewal date if present. Return ONLY valid JSON: "
        "{'has_expiry': bool, 'document_type': 'PASSPORT'|'NATIONAL_ID'|'DRIVERS_LICENSE'|'INSURANCE'|'WARRANTY'|'LEASE'|'OTHER', "
        "'expires_on': 'YYYY-MM-DD' or null, 'snippet': short phrase}."
    )
    user_msg: dict[str, Any] = {
        "role": "user",
        "content": f"Filename: {asset.filename}\nText: {(asset.extracted_text_preview or '')[:2500]}",
    }
    if asset.ext.lower() in IMAGE_EXTENSIONS and Path(asset.full_path).is_file():
        user_msg["images"] = [base64.b64encode(Path(asset.full_path).read_bytes()).decode("ascii")]

    payload = {
        "model": settings.local_vlm_model,
        "stream": False,
        "format": "json",
        "keep_alive": settings.local_vlm_keep_alive,
        "options": {"temperature": 0.0},
        "messages": [{"role": "system", "content": prompt}, user_msg],
    }
    try:
        async with gpu_manager._heavy_lock:
            gpu_manager._unload_heavy_models()
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(
                    f"{settings.ollama_base_url.rstrip('/')}/api/chat", json=payload
                )
                resp.raise_for_status()
                raw = (resp.json().get("message") or {}).get("content", "{}")
                parsed_json = json.loads(raw)
        if not parsed_json.get("has_expiry") or not parsed_json.get("expires_on"):
            return None
        dt = parse_date_string(str(parsed_json["expires_on"]))
        if not dt:
            return None
        return {
            "document_type": str(parsed_json.get("document_type") or "OTHER"),
            "expires_on": dt,
            "snippet": str(parsed_json.get("snippet") or "")[:200],
        }
    except Exception as exc:
        logger.debug("Local VLM expiry extraction skipped for %s: %s", asset.filename, exc)
        return None


async def scan_asset_for_expiry(
    db: AsyncSession, asset: Asset, *, use_local_vlm: bool = True
) -> TrackedExpiry | None:
    """Extract and upsert an expiration/renewal record for an asset (100% local)."""
    found = extract_expiry_regex(asset.filename, asset.extracted_text_preview or "")
    if not found and use_local_vlm:
        found = await extract_expiry_local_vlm(asset)
    if not found:
        return None

    existing = await db.scalar(select(TrackedExpiry).where(TrackedExpiry.asset_id == asset.id))
    if existing:
        existing.document_type = found["document_type"]
        existing.expires_on = found["expires_on"]
        existing.extracted_snippet = found["snippet"]
        await db.commit()
        await db.refresh(existing)
        return existing

    entry = TrackedExpiry(
        asset_id=asset.id,
        document_type=found["document_type"],
        title=asset.filename,
        expires_on=found["expires_on"],
        extracted_snippet=found["snippet"],
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return entry


async def list_upcoming_renewals(
    db: AsyncSession, *, within_days: int = 90, include_all: bool = False
) -> list[dict[str, Any]]:
    today = date.today()
    stmt = (
        select(TrackedExpiry)
        .where(TrackedExpiry.status == ExpiryStatus.ACTIVE)
        .order_by(TrackedExpiry.expires_on.asc())
    )
    rows = list((await db.scalars(stmt)).all())

    results: list[dict[str, Any]] = []
    for item in rows:
        days_rem = (item.expires_on - today).days
        if not include_all and days_rem > within_days:
            continue
        results.append(
            {
                "id": str(item.id),
                "asset_id": str(item.asset_id) if item.asset_id else None,
                "document_type": item.document_type,
                "title": item.title,
                "expires_on": item.expires_on.isoformat(),
                "days_remaining": days_rem,
                "urgency": classify_urgency(days_rem),
                "snippet": item.extracted_snippet,
                "verified_by_user": item.verified_by_user,
            }
        )
    return results
