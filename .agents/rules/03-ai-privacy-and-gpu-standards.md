---
description: Privacy-by-design, LLM output validation, cost governance, LangGraph HITL integrity, and 8GB VRAM safety rules.
---

# AI, Privacy Gate, LangGraph & Local GPU Standards

Apply these rules to all LLM integrations, LangGraph workflows, and GPU/extraction modules:

## 1. Privacy-by-Design (Zero Cloud Leakage)
- **Universal Privacy Gate:** Every cloud LLM entry point (classification, vision, near-duplicate diffing, or any future summarization/search helper) must check `WatchedRoot.local_only` and `detect_sensitivity()` (`app/graph/nodes.py`) **before** any external API call.
- **Fail Closed to Local:** If a file is flagged sensitive or `local_only`, route strictly to `local_classify_node` (or return `403` for cloud-only diff actions). Never send sensitive filenames, paths, previews, or images to DeepSeek or Claude.
- **Payload Minimization:** Truncate text previews (`<= 4,000` chars) and send only candidate metadata needed for classification.

## 2. Untrusted LLM Output Validation
- **Validate Every Field:** Treat all JSON from DeepSeek or Claude as untrusted input:
  - Safely parse JSON with defensive fallbacks (`_safe_parse_json`).
  - Validate `target_type` (`PROJECT` / `CATEGORY` / `NONE`) and verify `uuid.UUID(target_id)` parses cleanly **and** corresponds to an existing active `Project` or `Category` row in PostgreSQL before creating an `AssetLink`.
  - Validate any `suggested_move_folder` path so it resolves strictly within an authorized `Project.canonical_folder` or `WatchedRoot.root_path`. On any validation failure, park safely in `AssetStatus.INBOX`.

## 3. Cost Governance & Tiered Routing
- **Cheapest Tier First:** Deterministic rules & hashing -> local GPU (`BAAI/bge-m3`) -> DeepSeek (`deepseek-chat`) -> Claude escalation (`claude-sonnet-4-20250514`, reserved for images, confidence `0.55–0.85`, or near-duplicate diffs).
- **Mandatory Spend Guard:** Every cloud LLM call must verify `await can_spend_cloud(db)` beforehand and persist token counts via `await record_usage(db, ...)` immediately after (`app/services/cost_guard.py`).

## 4. LangGraph & HITL Integrity (`app/graph/`)
- **Unique Thread IDs & Durable Checkpoints:** Use unique per-run `thread_id` values backed by `AsyncPostgresSaver` and store the exact `thread_id` on `ActionProposal`.
- **Mandatory Human Approval:** Never let an AI agent execute physical disk moves, renames, or deletions autonomously—always pause via `interrupt()` and execute only through `SafeExecutor` after explicit user approval.

## 5. Local GPU & 8 GB VRAM Safety (`app/workers/gpu_service.py`)
- **Mutual Exclusion Lock:** Keep `Docling` OCR and `faster-whisper` behind `RTX3070TiManager._heavy_lock` so they never share 8 GB VRAM concurrently; call `torch.cuda.empty_cache()` on eviction and `gpu_manager.maybe_evict_idle()` after jobs.
- **CPU Fallback:** Every extraction and embedding path must remain functional when `ENABLE_LOCAL_GPU=false` or CUDA is unavailable.
