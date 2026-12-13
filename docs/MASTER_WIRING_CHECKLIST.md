# Solid Engine — Master Drop-In Module Wiring Checklist

Use this checklist to wire all **13 standalone drop-in modules** cleanly into your Solid Engine repository in one pass without missing a migration, router, graph node, or UI panel.

## 1. Unzip All Modules into Your Repo Root

Extract each `module-*.zip` directly into the root of your `solid-engine` repo (every archive already uses `backend/...` and `frontend/...` relative paths):

- [x] `module-project-health-backup-monitor.zip`
- [x] `module-websocket-live-notifications.zip`
- [x] `module-local-vlm-privacy-classifier.zip`
- [x] `module-feedback-learning-rules.zip`
- [x] `module-file-preview-diff.zip`
- [x] `module-scoped-project-rag-chat.zip`
- [x] `module-automated-backup-runner.zip`
- [x] `module-quarantine-storage-analytics.zip`
- [x] `module-integration-e2e-harness.zip`
- [x] `module-expiry-renewal-tracker.zip`
- [x] `module-project-timeline-digest.zip`
- [x] `module-encrypted-personal-vault.zip`
- [x] `module-cloud-reconciliation-connector.zip`

## 2. Install Extra Dependencies & Optional CLIs

- [x] **Python (`backend/.venv`)**:
  `cryptography>=43.0.0` added to `backend/pyproject.toml`.
  *(Optional, only if using direct Google Drive API v3 instead of `rclone`)*:
  ```bash
  pip install google-api-python-client google-auth-oauthlib
  ```
- [ ] **Local Vision Model (RTX 3070 Ti 8GB)** — for `module-local-vlm-privacy-classifier` and `module-expiry-renewal-tracker`:
  ```bash
  ollama pull qwen2.5vl:7b   # 8 GB NVIDIA card; any other PC: ollama pull qwen2.5:3b (or use the Install button on System Check)
  ```
- [ ] **Cloud Sync / Offload CLI** — for `module-automated-backup-runner` and `module-cloud-reconciliation-connector`:
  ```bash
  rclone config   # Configure e.g. a remote named `gdrive`
  ```
- [ ] *(Optional)* Install [age](https://www.google.com/search?q=https%3A%2F%2Fgithub.com%2FFiloSottile%2Fage) on PATH if you want the `AGE_CLI` vault backend alongside the built-in `AES_256_GCM` cipher.

## 3. Add Module Environment Variables to `.env`

- [ ] Append any optional overrides you need to your root `.env`:
  ```env
  # Local VLM (Ollama on RTX 3070 Ti)
  OLLAMA_BASE_URL=http://localhost:11434
  LOCAL_VLM_MODEL=qwen2.5vl:7b

  # Automated Backup Runner
  BACKUP_SNAPSHOT_DIR=./backups
  BACKUP_RETENTION_COUNT=7

  # Encrypted Personal Vault
  VAULT_DIR_NAME=.solid_vault
  VAULT_AUTO_LOCK_SECONDS=900
  # Optional AGE_CLI keys:
  # AGE_RECIPIENT=age1...
  # AGE_IDENTITY_FILE=/path/to/keys.txt

  # Optional Google Drive OAuth (if not using rclone)
  # GDRIVE_OAUTH_TOKEN_PATH=gdrive_token.json
  ```

## 4. Run One Combined Alembic Database Migration

- [x] Import all **4 new ORM model modules** inside `backend/alembic/env.py` so `Base.metadata` sees every table:
  ```python
  from app.db.models_rules import SmartRule  # noqa: F401
  from app.db.models_expiry import TrackedExpiry  # noqa: F401
  from app.db.models_vault import VaultItem  # noqa: F401
  from app.db.models_cloud import (  # noqa: F401
      CloudRemoteItem,
      CloudReconciliationRecord,
  )
  ```
- [x] Generate and apply the single combined migration:
  ```bash
  cd backend
  alembic revision --autogenerate -m "add drop-in module tables"
  alembic upgrade head
  ```

## 5. Register All 11 FastAPI Routers in `backend/app/main.py`

- [x] Add these imports and `app.include_router(...)` calls in `backend/app/main.py`:
  ```python
  from app.api.routes_health import router as health_router
  from app.api.routes_ws import router as ws_router
  from app.api.routes_rules import router as rules_router
  from app.api.routes_preview import router as preview_router
  from app.api.routes_rag import router as rag_router
  from app.api.routes_backup import router as backup_router
  from app.api.routes_analytics import router as analytics_router
  from app.api.routes_expiry import router as expiry_router
  from app.api.routes_timeline import router as timeline_router
  from app.api.routes_vault import router as vault_router
  from app.api.routes_cloud import router as cloud_router

  for r in (
      health_router,
      ws_router,
      rules_router,
      preview_router,
      rag_router,
      backup_router,
      analytics_router,
      expiry_router,
      timeline_router,
      vault_router,
      cloud_router,
  ):
      app.include_router(r)
  ```

## 6. Wire the 2 New LangGraph Nodes (`backend/app/graph/workflow.py`)

- [x] **Zero-LLM Smart Rules Fast-Path** (`module-feedback-learning-rules`):
  - Import `rule_fastpath_node` and `route_after_rules` from `app.graph.rule_fastpath`.
  - Add `rule_fastpath_node` right before your DeepSeek/Claude classification node and branch with `route_after_rules` so deterministic matches skip cloud LLM calls.
- [x] **100% Local Privacy VLM Classifier** (`module-local-vlm-privacy-classifier`):
  - Import `local_vlm_classify_node` from `app.graph.local_classifier`.
  - Route `local_only=True` or PII-flagged assets from your Privacy Gate to `local_vlm_classify_node` instead of any cloud API.

## 7. Mount All 9 React UI Components

| Component | Module | Recommended Page |
| :--- | :--- | :--- |
| `<LiveToastFeed />` | WebSocket Live Notifications | `App.tsx` (global overlay) |
| `<ProjectHealthPanel />` | Project Health & Backup Monitor | `DashboardPage.tsx` |
| `<StorageQuarantinePanel />` | Quarantine & Storage Analytics | `DashboardPage.tsx` or `InboxAuditPage.tsx` |
| `<RenewalAlertsPanel />` | Expiry & Renewal Tracker | `DashboardPage.tsx` or `HubPage.tsx` |
| `<SideBySideDiffModal />` | File Preview & Side-by-Side Diff | `DuplicatesPage.tsx` |
| `<ProjectChatDrawer />` | Scoped 'Ask Your Projects' RAG Chat | `HubPage.tsx` |
| `<ProjectTimelinePanel />` | Project Timeline & Weekly Digest | `HubPage.tsx` |
| `<PersonalVaultPanel />` | Encrypted Personal Vault | `HubPage.tsx` (Personal tab) |
| `<CloudReconciliationPanel />` | Cloud Reconciliation & Safe Offload | `HubPage.tsx` or `DashboardPage.tsx` |

## 8. Run Full Wiring Verification & Test Suite

- [x] Run the static wiring verifier & all checks from `module-integration-e2e-harness`:
  ```bash
  cd backend
  python scripts/verify_wiring.py
  python scripts/run_all_checks.py
  ```
- [x] Run all module unit & E2E tests together:
  ```bash
  pytest backend/tests/ -v
  ```
- [ ] Launch Solid Engine with `SolidEngine.bat` (Windows) or `./start.sh` (macOS/Linux) and confirm `/docs` lists all 11 new API route groups with zero startup errors.
