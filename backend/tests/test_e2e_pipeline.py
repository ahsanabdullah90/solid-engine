from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from app.main import app

RUN_LIVE_E2E = os.getenv("RUN_LIVE_E2E", "0") == "1"


@pytest.mark.skipif(
    not RUN_LIVE_E2E,
    reason="Set RUN_LIVE_E2E=1 with Docker PostgreSQL+Redis running to execute full live E2E tests.",
)
@pytest.mark.asyncio
async def test_e2e_ingest_dedup_quarantine_rollback_and_missing(tmp_path: Path) -> None:
    """Full live E2E test: health -> add root -> reconcile -> exact dedup -> quarantine -> rollback -> MISSING."""
    transport = httpx.ASGITransport(app=app)
    root_id: str | None = None

    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        # 1. Verify infrastructure health
        health = (await client.get("/api/health")).json()
        assert health["status"] == "ok", f"Infrastructure not healthy: {health}"

        # 2. Prepare temp files (two exact duplicates + one unique file)
        payload = b"Solid Engine E2E zero-loss verification payload\n" * 4000
        orig = tmp_path / "proposal_canonical.txt"
        dup = tmp_path / "proposal_copy (1).txt"
        unique = tmp_path / "notes_unique.txt"
        orig.write_bytes(payload)
        dup.write_bytes(payload)
        unique.write_text("Unique project notes", encoding="utf-8")

        try:
            # 3. Register temp watched root & reconcile
            create_resp = await client.post(
                "/api/roots",
                json={
                    "name": f"e2e_tmp_{tmp_path.name}",
                    "root_path": str(tmp_path),
                    "local_only": True,
                    "is_project_container": False,
                },
            )
            assert create_resp.status_code == 201
            root_id = create_resp.json()["id"]

            rec_resp = await client.post(f"/api/roots/{root_id}/reconcile")
            assert rec_resp.status_code == 200
            assert rec_resp.json()["stats"]["scanned"] == 3

            # 4. Verify exact duplicate detection
            dups = (await client.get("/api/duplicates")).json()
            matching_groups = [
                g
                for g in dups
                if any(m["filename"] == "proposal_canonical.txt" for m in g["members"])
            ]
            assert len(matching_groups) == 1
            group = matching_groups[0]
            assert group["match_type"] == "EXACT"
            assert group["reclaimable_bytes"] == len(payload)

            # 5. Resolve duplicate -> redundant copy moves safely to .solid_quarantine/
            canonical_id = next(
                m["asset_id"] for m in group["members"] if m["filename"] == "proposal_canonical.txt"
            )
            res_resp = await client.post(
                f"/api/duplicates/{group['id']}/resolve",
                json={"canonical_asset_id": canonical_id},
            )
            assert res_resp.status_code == 200
            assert orig.exists()
            assert not dup.exists()
            assert any((tmp_path / ".solid_quarantine").rglob("*proposal_copy (1).txt"))

            # 6. Test one-click AuditLog rollback
            logs = (await client.get("/api/audit?limit=10")).json()
            q_log = next(
                ln
                for ln in logs
                if ln["action_type"] == "QUARANTINE" and ln["source_path"] == str(dup.resolve())
            )
            rb_resp = await client.post(f"/api/audit/{q_log['id']}/rollback")
            assert rb_resp.status_code == 200
            assert dup.exists()
            assert dup.read_bytes() == payload

            # 7. Test missing-file detection (never silently deleted from catalog)
            unique.unlink()
            rec2 = await client.post(f"/api/roots/{root_id}/reconcile")
            assert rec2.status_code == 200
            assert rec2.json()["stats"]["missing"] >= 1

            missing_assets = (
                await client.get(f"/api/assets?status=MISSING&root_id={root_id}")
            ).json()
            assert any(a["filename"] == "notes_unique.txt" for a in missing_assets)
        finally:
            if root_id:
                await client.delete(f"/api/roots/{root_id}")
