# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `A9-rem` | Wire rail badge and live toast for `CLOUD_CONSENT_NEEDED` | `frontend/src/App.tsx`, `InboxAuditPage.tsx`; vitest for badge/toast. |
| `C3-rem` | Make open circuit breakers pause/skip work while open | `backend/app/services/incidents.py`, `arq_worker.py`, `gpu_service.py`; pytest breaker open/skip/recover. |
| `E2-rem` | Live cloud checksum re-check before purging cloud-offloaded files | `backend/app/services/storage_analytics.py`, `routes_analytics.py`; skip file if cloud check fails; pytest. |
| `E4-rem` | 7-day vault hold + "Remove the readable copy now?" prompt | `backend/app/services/personal_vault.py`, `routes_vault.py`, `PersonalVaultPanel.tsx`; use `VAULT_ORIGINAL_HOLD_DAYS`, never automatic; pytest + vitest. |
| `F2-rem` | Pause any unsafe existing watched folder found at startup with an incident | `backend/app/main.py`; check against app/`DATA_DIR`/`MODELS_DIR`/backup paths; pytest. |
| `F4/F7-rem` | Volume-serial fallback matching for relocated drives + "Online-only" label in UI | `backend/app/services/root_marker.py`, `storage_volumes.py`, frontend screens; pytest + vitest. |
| `I2-rem` | Full pre-call spend-cap reservation before each cloud call | `backend/app/services/cost_guard.py`, `llm_clients.py`; DB row lock, settle after, estimate failed calls; pytest. |
| `I5` | Windows `\\?\` long paths, locked-file retry/clear move error, skipped-folder incident | `backend/app/services/hashing.py`, `executor.py`, `watcher/reconciler.py`; pytest. |
| `I6-rem` | 30-day finished sorting checkpoint cleanup, orphan thumbnail cleanup, yearly usage summary | `backend/app/workers/arq_worker.py`, `config.py`; nightly retention job; pytest. |
| `Batch Z` | Final audit across all merged fixes, `AGENTS.md` §8 safety rules, and docs alignment | Read-only audit by Opus after the batches above merge/park; run full check (`AGENTS.md` §7). |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `I3` | Check PostgreSQL/Redis port ownership on startup; add `API_PORT` / `UI_PORT` | Needs owner OK on auto-picking ports and writing `.env`. |
| `I7` | Generate PostgreSQL and Redis passwords on first run and store in `.env` | Needs owner OK on changing live DB/Redis credentials. |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after `Batch Z`; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
