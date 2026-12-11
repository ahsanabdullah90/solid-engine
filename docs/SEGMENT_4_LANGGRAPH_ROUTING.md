# Segment 4: LangGraph Orchestration, DeepSeek + Claude Routing & HITL Approvals

## What Was Added

Segment 4 wires the intelligence and human-in-the-loop safety layer on top of Segments 1–3:

| File | Responsibility |
| :--- | :--- |
| `backend/app/services/cost_guard.py` | Tracks DeepSeek & Claude token spend in `api_usage_logs` and enforces `DAILY_API_SPEND_CAP_USD`. |
| `backend/app/services/llm_clients.py` | Async `classify_with_deepseek()` (bulk JSON routing), `review_with_claude()` (low-confidence escalation + native vision), and `compare_near_duplicates_with_claude()` (2-sentence draft diffing). |
| `backend/app/graph/state.py` | Typed `FileProcessingState` shared across all LangGraph nodes. |
| `backend/app/graph/nodes.py` | Privacy Gate (routes `local_only` or PII-flagged files locally), DeepSeek bulk classifier, Claude escalation, zero-orphan Inbox parking, `interrupt()` HITL approval pause, and `SafeExecutor` execution. |
| `backend/app/graph/workflow.py` | Compiled LangGraph `StateGraph` backed by `AsyncPostgresSaver` (`run_file_workflow` + `resume_file_workflow`). |
| `backend/app/api/routes_graph.py` | REST endpoints: `POST /api/assets/{id}/classify`, `GET /api/proposals`, `POST /api/proposals/{id}/decide`, `POST /api/duplicates/{id}/diff`, and `GET /api/usage/today`. |
| `backend/tests/test_segment_4.py` | Unit tests for the Privacy Gate and API spend estimator. |

## End-to-End Flow

1. `watchdog` detects a new file -> `ARQ` runs 3-stage exact dedup -> `extract_and_embed_job` extracts text/OCR and `bge-m3` vectors -> `classify_asset_job` invokes LangGraph.
2. **Privacy Gate**: Sensitive files (`local_only` roots or passport/CNIC/bank/medical patterns) stay 100% local and never touch cloud APIs.
3. **Model Tiering**: Non-sensitive text goes to **DeepSeek** first. Images or medium-confidence files (`0.55` to `0.85`) escalate to **Claude**.
4. **Zero-Orphan & HITL Safety**: High-confidence metadata links apply automatically; low-confidence files land in the **Inbox**; any physical disk move pauses via LangGraph `interrupt()` until you approve via `POST /api/proposals/{id}/decide`.

## Next Segment Preview

**Segment 5** builds the **Local Web Control Center UI** (React + Vite + Tailwind) with all four views: Health Dashboard, Project & Personal Hub, Duplicate Resolver (with Claude diff viewer), and Approval Inbox + Audit Rollback.
