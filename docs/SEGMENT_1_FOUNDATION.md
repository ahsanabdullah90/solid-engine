# Segment 1: Core Infrastructure, Database Schema & FastAPI Foundation

## What Was Built

Segment 1 establishes the zero-loss data foundation that all later segments (file watcher, RTX 3070 Ti GPU worker, LangGraph router, and web UI) rely on:

| File | Responsibility |
| :--- | :--- |
| `docker-compose.yml` | Runs `pgvector/pgvector:pg16` (relational + vector + LangGraph checkpoints) and `redis:7-alpine` (ARQ queue) with health checks and persistent volumes. |
| `.env.example` | Documents all DB, Redis, DeepSeek, Claude, GPU, and safety threshold environment variables. |
| `backend/app/config.py` | Strongly typed `pydantic-settings` configuration with default ignore globs (`.git`, `node_modules`, `.solid_quarantine`, temp files) and confidence thresholds. |
| `backend/app/db/models.py` | 10 SQLAlchemy 2.0 async tables with B-tree and `pgvector` HNSW indexes for fast 3-stage deduplication, semantic search, HITL proposals, and immutable audit logging. |
| `backend/app/db/session.py` | Async SQLAlchemy engine, `AsyncSessionLocal`, `pgvector` extension initializer, and FastAPI `get_db()` dependency. |
| `backend/app/db/seed.py` | Idempotently seeds starter Personal categories (`Finance`, `Identity`, `Health`, `Learning`, `Media`, `Home`), marking sensitive categories `is_sensitive=True`. |
| `backend/alembic/` | Async Alembic migration setup pre-configured with `pgvector` support. |
| `backend/app/api/routes.py` | Working REST endpoints for `/api/health`, `/api/roots`, `/api/projects`, and `/api/categories`. |
| `backend/app/main.py` | FastAPI entry point with startup lifespan (DB + seed) and local frontend CORS. |

## Database Schema Overview

- **`watched_roots`**: Tracks monitored folders. Setting `local_only=True` enforces that LangGraph routes files inside that root exclusively to your local RTX 3070 Ti—never to DeepSeek or Claude. Setting `is_project_container=True` tells the watcher to treat subfolders with `.git` / `pyproject.toml` / `package.json` as Project units instead of indexing thousands of dependency files.
- **`assets`**: Stores `size_bytes`, `fast_hash` (64KB head+tail), `sha256`, `perceptual_hash`, and a 1024-dim `embedding` (`BAAI/bge-m3`) indexed with `HNSW`. Lifecycle statuses include `INBOX` (zero-orphan queue), `QUARANTINED`, and `MISSING` (tracks vanished files instead of silently deleting them).
- **`projects` & `categories` + `asset_links`**: Many-to-many linking with `confidence`, `rationale`, `source` (`RULE`, `LOCAL_GPU`, `DEEPSEEK`, `CLAUDE`, `USER`), and `verified_by_user`.
- **`duplicate_groups` & `duplicate_members`**: Clusters `EXACT`, `NEAR_TEXT`, and `NEAR_IMAGE` duplicates with a `canonical_score` and `diff_summary`.
- **`action_proposals` & `audit_logs`**: Links every file move/quarantine proposal to a `langgraph_thread_id` and records an append-only ledger with `sha256_before` / `sha256_after` for one-click rollback.
- **`api_usage_logs`**: Tracks DeepSeek and Claude token usage so `cost_guard.py` can enforce `DAILY_API_SPEND_CAP_USD`.

## Next Segment Preview

**Segment 2** adds the real-time `watchdog` file monitor, nightly reconciler (rename & `MISSING` recovery), ARQ async worker, 3-stage exact deduplication engine, and hash-verified `SafeExecutor` (move, quarantine, rollback).
