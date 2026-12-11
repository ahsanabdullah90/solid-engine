# Segment 3: RTX 3070 Ti Local GPU Worker, Extraction & Hybrid Search

## What Was Added

Segment 3 brings your **NVIDIA RTX 3070 Ti (8GB VRAM)** online for zero-cost, private content extraction, `BAAI/bge-m3` semantic embeddings, `pgvector` hybrid search, and near-duplicate detection:

| File | Responsibility |
| :--- | :--- |
| `backend/app/services/extractors.py` | CPU-first extraction for text/Markdown/code, `.docx`, and digital `.pdf` (`pypdf`), plus 256px image thumbnail generation. Flags `needs_ocr=True` only on sparse/scanned PDFs or images, and `needs_transcription=True` on audio/video. |
| `backend/app/workers/gpu_service.py` | `RTX3070TiManager` with a single-concurrency `asyncio.Lock`: keeps `BAAI/bge-m3` FP16 (~1.5GB VRAM) warm while loading heavy models (`Docling` OCR or `faster-whisper` INT8) exclusively on demand and evicting them after `GPU_IDLE_UNLOAD_SECONDS`. |
| `backend/app/services/near_dedup.py` | `pgvector` cosine-similarity near-duplicate grouping (`>= 0.94` for docs), 64-bit `perceptual_hash` Hamming distance (`<= 4` for images), and Reciprocal Rank Fusion (RRF) hybrid search. |
| `backend/app/workers/arq_worker.py` | Adds `extract_and_embed_job` and wires `ingest_file_job` to enqueue it automatically for every `NEW` asset. |
| `backend/app/api/routes_search.py` | Adds `GET /api/gpu/status`, `POST /api/assets/{asset_id}/index`, and `POST /api/search`. |
| `backend/tests/test_segment_3.py` | Unit tests for extraction, pHash Hamming distance, and RRF ranking. |

## Installing Optional GPU Dependencies (RTX 3070 Ti)

Inside your `backend/.venv`:

```bash
# Install PyTorch with CUDA 12.x first (recommended on Windows/Linux for RTX 3070 Ti)
pip install torch --index-url https://download.pytorch.org/whl/cu124

# Install Segment 3 GPU extras (sentence-transformers, docling, faster-whisper)
pip install -e ".[gpu,dev]"
```

## Quick Verification Flow

1. Check GPU telemetry: `GET http://localhost:8000/api/gpu/status` -> confirms `NVIDIA GeForce RTX 3070 Ti` and live VRAM usage.
2. Index a tracked file on demand: `POST /api/assets/{asset_id}/index`.
3. Run hybrid semantic + keyword search:
   ```json
   POST /api/search
   { "query": "invoice from October", "use_semantic": true, "limit": 10 }
   ```
4. Check `GET /api/duplicates` to see `NEAR_TEXT` and `NEAR_IMAGE` groups alongside `EXACT` duplicates.

## Next Segment Preview

**Segment 4** adds the **LangGraph Orchestration Layer** (`AsyncPostgresSaver`, Privacy Gate, `DeepSeek` bulk classifier, `Claude` low-confidence & near-duplicate diff reviewer, `cost_guard.py` daily spend cap, and `interrupt()` HITL approval endpoints).
