# Solid Engine v2 — Error Handling, Anti-Loop Resilience & Crash Reporting

Solid Engine v2 is designed to **never enter infinite error loops, runaway retries, or silent stuck states**. Whenever a background worker, watcher, GPU task, LangGraph node, API route, or frontend view fails or crashes, the failure is bounded, quarantined into a terminal state, and surfaced in a **centralized notification & crash-report channel** so the user immediately knows what happened and can report a clean diagnostic bundle back.

---

## 1. Anti-Loop & Bounded-State Guarantees

| Failure Mode | Anti-Loop Control | Terminal / Safe State |
| :--- | :--- | :--- |
| **ARQ Job Failures** (`ingest_file_job`, `extract_and_embed_job`, `classify_asset_job`) | Cap retries to **3 attempts** with exponential backoff; do not re-enqueue failed jobs automatically on the same asset state. | Transition asset to `AssetStatus.ERROR`, log incident, and wait for manual retry or a new file modification (`sha256` / `mtime` change). |
| **Watcher Self-Trigger Loops** (`daemon.py`) | Ignore `.solid_quarantine`, `.solid_cache`, and `*.solid_tmp`; apply a **per-path failure cooldown** so a repeatedly crashing file cannot trigger endless `watchdog` → ARQ cycles. | Skip re-enqueue during cooldown and surface a `WARNING` / `ERROR` incident. |
| **LangGraph Cycles & Hangs** (`workflow.py`, `nodes.py`) | Keep graph edges strictly acyclic (`START → load_context → privacy_gate → classify → apply_or_propose → hitl_approval/END`), enforce explicit `recursion_limit` and HTTP client timeouts. | Fail closed to `AssetStatus.INBOX` (if recoverable) or `AssetStatus.ERROR` (if unrecoverable); never bounce between DeepSeek and Claude. |
| **External Service Outages** (PostgreSQL, Redis, CUDA, DeepSeek, Claude) | Short-lived **circuit breakers** open after consecutive failures to stop tight retry storms and fall back where safe (e.g., cloud LLM → `local_classify_node`, GPU → CPU fallback). | Emit a `CRITICAL` (DB/Redis) or `WARNING` (LLM/GPU fallback) incident once per outage window rather than spamming per file. |
| **Stuck Processing States** | Enforce ARQ `job_timeout` (`900s`) and periodic stale-asset sweeps for assets lingering in `NEW` or `INDEXED` past threshold. | Flag stalled assets with an actionable incident and allow 1-click re-index/re-classify. |

---

## 2. Centralized Crash & Failure Notification Architecture

Every service reports unrecovered errors into a unified three-layer notification pipeline so failures are visible even if the database or UI is down:

```mermaid
flowchart LR
    API["FastAPI API & Middleware"] --> INC["Layer 1: PostgreSQL system_incidents"]
    WRK["ARQ Worker & GPU Manager"] --> INC
    WCH["Watchdog Daemon"] --> INC
    LG["LangGraph Workflow"] --> INC

    API -->|"Always / DB-Down Fallback"| FILE["Layer 2: .solid_cache/logs/crash_report.jsonl"]
    WRK -->|"Always / DB-Down Fallback"| FILE
    WCH -->|"Always / DB-Down Fallback"| FILE
    LG -->|"Always / DB-Down Fallback"| FILE

    INC -->|"GET /api/incidents"| UI["Layer 3: Control Center UI Alert Banner & Crash Panel"]
    FE["React Error Boundary (App.tsx)"] --> UI
    UI -->|"1-Click Copy Bug Report"| USER["Redacted Markdown Report for User & AI Assistant"]
    FILE -->|"Readable When API/DB Offline"| USER
```

### Layer 1 — Persistent Incident Store (`system_incidents` + `/api/incidents`)
All non-fatal errors and unhandled crashes that occur while PostgreSQL is reachable are persisted in a dedicated `system_incidents` table and exposed via `GET /api/incidents`, `POST /api/incidents/{id}/resolve`, and `POST /api/incidents/{id}/retry`:

- `id` (`UUID`): Unique incident identifier for tracking and reporting.
- `created_at` (`TIMESTAMPTZ`, UTC): Exact failure timestamp.
- `service` (`api` | `worker` | `watcher` | `gpu` | `langgraph` | `frontend`): Originating subsystem.
- `severity` (`WARNING` | `ERROR` | `CRITICAL`): Impact level (`CRITICAL` for DB/Redis/disk safety failures, `ERROR` for failed jobs/unhandled exceptions, `WARNING` for degraded fallbacks).
- `error_code` (`str`): Machine-readable category (e.g., `ARQ_MAX_RETRIES`, `CUDA_OOM`, `LLM_TIMEOUT`, `SAFE_MOVE_ABORTED`, `UNHANDLED_EXCEPTION`).
- `message` (`text`): Concise human-readable summary of what failed and why.
- `traceback` (`text`, sanitized): Stack trace with API keys, auth headers, and sensitive document previews stripped.
- `context` (`JSONB`): Correlation IDs (`asset_id`, `root_id`, `group_id`, `proposal_id`, `thread_id`), retry count, and active model/config flags.
- `resolved_at` (`TIMESTAMPTZ | None`): Timestamp when dismissed, resolved, or retried successfully.

### Layer 2 — Offline Fallback Crash File (`.solid_cache/logs/crash_report.jsonl`)
If PostgreSQL, Redis, or FastAPI itself crashes or cannot be reached, every backend process writes a structured JSON-lines entry to `.solid_cache/logs/crash_report.jsonl` (with log rotation so disk usage stays bounded):

- Never requires DB or network availability to record a crash.
- Automatically redacts `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, connection passwords, and any text from `local_only` or sensitive (`SENSITIVE_PATTERNS`) files.
- Can always be opened directly or shared even when the Control Center UI cannot connect to the backend.

### Layer 3 — Control Center UI Notification & 1-Click Bug Report
Inside the React Control Center (`frontend/`):

1. **Global React Error Boundary (`src/App.tsx`):** Catches rendering/runtime exceptions anywhere in the UI so a frontend bug never leaves a blank white screen—renders a recovery card with **Reload View** and **Copy Bug Report**.
2. **Global Alert Banner & Sidebar Badge:** Whenever `GET /api/incidents?unresolved=true` returns active `ERROR` or `CRITICAL` items (or `/api/health` is `degraded` / `offline`), a persistent badge on **Health Dashboard** and a top dismissible banner alert the user immediately.
3. **System Alerts & Crash Log Panel (`DashboardPage.tsx`):** Lists recent unresolved incidents with severity, service name, affected `asset_id`/path, and three actions:
   - **Retry** (re-triggers the failed asset/job safely, resetting retry counter once).
   - **Mark Resolved** (clears the banner after inspection).
   - **Copy Bug Report** (copies a pre-formatted, redacted Markdown diagnostic report to the clipboard).

---

## 3. How to Report a Failure Back

When an alert appears in the **Health Dashboard** (or if the backend fails to start), click **Copy Bug Report** (or copy the latest entry from `.solid_cache/logs/crash_report.jsonl`) and paste it back. The standardized report format contains everything needed to diagnose and fix the root cause without leaking secrets:

```markdown
### Solid Engine Bug Report
- **Incident ID:** `<uuid>`
- **Timestamp (UTC):** `YYYY-MM-DDTHH:MM:SSZ`
- **Service / Severity:** `worker` / `ERROR`
- **Error Code:** `ARQ_MAX_RETRIES`
- **System Health:** `db=ok | pgvector=ok | redis=ok | gpu=RTX 3070 Ti (4120/8192 MB)`
- **Context:** `asset_id=<uuid>, root_id=<uuid>, retries=3/3`
- **What Happened:** `<concise error message>`
- **Sanitized Traceback / Logs:**
  ```text
  <redacted stack trace — no API keys or sensitive file contents>
  ```
```

### Privacy & Redaction Checklist for Reports
Before sharing logs manually from terminal output or `crash_report.jsonl`:
- Confirm `.env` values (`DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `DATABASE_URL` credentials) are redacted.
- Confirm file text previews from `local_only` roots or sensitive documents (finance, identity, health) are omitted.
