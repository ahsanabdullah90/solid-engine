# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `I5` | Windows `\\?\` long paths, locked-file retry/clear move error, skipped-folder incident | `backend/app/services/hashing.py`, `executor.py`, `watcher/reconciler.py`; pytest. |
| `I6-rem` | 30-day finished sorting checkpoint cleanup, orphan thumbnail cleanup, yearly usage summary | `backend/app/workers/arq_worker.py`, `config.py`; nightly retention job; pytest. |
| `Batch Z` | Final audit across all merged fixes, `AGENTS.md` §8 safety rules, and docs alignment | Read-only audit by Opus after the batches above merge/park; run full check (`AGENTS.md` §7). |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `I3` | Check PostgreSQL/Redis port ownership on startup; add `API_PORT` / `UI_PORT` | Owner OK 2026-12-26. Build after the real-file test, or sooner if ports clash. |
| `I7` | Generate PostgreSQL and Redis passwords on first run and store in `.env` | Owner OK 2026-12-26. Build after the real-file test and a verified backup. |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after `Batch Z`; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
