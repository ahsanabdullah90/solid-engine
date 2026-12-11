# Segment 2: Real-Time Watcher, Reconciler, 3-Stage Dedup & Safe Executor

## What Was Added

Segment 2 builds the deterministic, zero-data-loss engine on top of Segment 1—with zero LLM cost:

| File | Responsibility |
| :--- | :--- |
| `backend/app/services/hashing.py` | Streaming 64KB head+tail `fast_hash`, 1MB streaming `sha256`, optional `imagehash` perceptual hash, ignore-glob matching, and code-repo detection. |
| `backend/app/services/dedup.py` | 3-stage exact deduplication (`size_bytes` -> `fast_hash` -> `sha256`), `DuplicateGroup` clustering, and deterministic canonical-copy scoring. |
| `backend/app/services/executor.py` | `SafeExecutor` for hash-verified atomic moves, soft-delete `.solid_quarantine/YYYY-MM-DD/` isolation, and one-click `rollback_audit_log()`. |
| `backend/app/watcher/reconciler.py` | Full directory reconciliation: indexes new/changed files, recovers externally moved/renamed files via `sha256`, skips code-repo dependency trees, and flags vanished files as `MISSING`. |
| `backend/app/watcher/daemon.py` | Real-time `watchdog` observer with 4-second save debouncing that enqueues jobs into ARQ (Redis). |
| `backend/app/workers/arq_worker.py` | Async Redis worker (`ingest_file_job`, `handle_deleted_path_job`, nightly `reconcile_all_roots_job` at 03:00 UTC). |
| `backend/app/api/routes_ops.py` | REST endpoints for triggering scans, browsing assets/missing files, resolving duplicates, and rolling back audit logs. |
| `backend/tests/test_segment_2.py` | Unit tests verifying fast/full hashing, ignore rules, and hash-verified moves. |

## Running All 3 Services Locally

Open three terminals inside `backend/` (with your virtual environment activated and `docker compose up -d` running):

1. **FastAPI Server**:
   ```bash
   uvicorn app.main:app --reload --port 8000
   ```
2. **ARQ Background Worker**:
   ```bash
   arq app.workers.arq_worker.WorkerSettings
   ```
3. **Real-Time File Watcher Daemon**:
   ```bash
   python -m app.watcher.daemon
   ```

## Quick Verification Flow

1. Register a test folder via `POST /api/roots` in Swagger (`http://localhost:8000/docs`).
2. Trigger an initial scan via `POST /api/roots/{root_id}/reconcile`.
3. Copy any file twice inside that folder -> call `GET /api/duplicates` to inspect the grouped duplicate and reclaimable bytes.
4. Resolve it via `POST /api/duplicates/{group_id}/resolve` -> the non-canonical copy moves to `<root>/.solid_quarantine/YYYY-MM-DD/`.
5. Call `GET /api/audit` and test one-click recovery via `POST /api/audit/{audit_id}/rollback`.

## Next Segment Preview

**Segment 3** adds the **RTX 3070 Ti (8GB VRAM) Local GPU Worker** (`gpu_service.py`) for `BAAI/bge-m3` embeddings, `Docling` PDF/DOCX/OCR extraction, `pgvector` near-duplicate detection, and automatic VRAM idle unloading.
