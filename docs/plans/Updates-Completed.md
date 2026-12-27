# Updates Completed

Newest-first log of finished updates (when done, what changed, and how it was built).

| Date | ID / Area | What was done & how | Branch |
| --- | --- | --- | --- |
| 2026-12-27 | `Phase 1G` (status refresh) | `STATUS.md` says PRs 17 and 18 are merged, quotes the full CI run on `main`, sets Now to the real-file trial and records the owner's 27 December decisions; docs only | `claude/project-thread-r230fs` |
| 2026-12-27 | Batch Z package A (what leaves the computer) | Chat and sorting send no folder paths (project folders go as stand-ins and are mapped back); chat checks headings and parent categories; cloud upload needs the override for private, private-category, unread and unreadable files; offload uses the hash-verified move, records the quarantine path and can be restored; digest, chat, expiry and duplicate compare reserve and settle their cost; pytest | `claude/project-thread-r230fs` |
| 2026-12-27 | `Batch Z` (files, approvals, docs) | A rename outside the app keeps the file's links (SHA-256 recorded on reading and backfilled; matched even before the old path is flagged missing); found files get their status back (migration `0011_status_before_missing`); a refused destination can be approved again; the Inbox reports what really happened; missed approval expiry is caught up; router list and PR template corrected | `claude/project-thread-mudtax` |
| 2026-12-26 | `I6-rem` | Nightly cleanup (`services/retention.py`) also removes saved steps of sorting runs finished over 30 days ago (never one with an open approval) and thumbnails of files that are gone, and turns cloud calls older than a year into monthly totals (`api_usage_monthly`, migration `0010_usage_monthly`); a missed night is caught up and a failed step does not stop the others; pytest | `claude/project-thread-ej7pc4` |
| 2026-12-26 | `I5` | Windows long paths (drive and network) for scanning, reading and moving (`hashing.openable_path`); a locked file is retried briefly on a move and on every scan; a failed approved move marks the proposal `FAILED` with a clear reason and can be sorted again; unreadable folders give one `SCAN_FOLDERS_SKIPPED` incident per scan and their files are not marked missing; pytest + vitest | `claude/project-thread-ej7pc4` |
| 2026-12-26 | Checks & DeepSeek | Fixed two backend tests that failed in CI (approval test lacked the file fingerprint; drive-letter test assumed Windows); the daily CI skips only a commit that already passed and fails while its last full run failed; DeepSeek backup uses `deepseek-flash` without thinking, with peak-hour rates in the spend guard; pytest | `claude/project-thread-ej7pc4` |
| 2026-12-21 | `I2-rem` | Cloud calls in sorting reserve their estimated cost first (`reserve_cloud_call`, one advisory database lock) and settle the real cost after (`settle_cloud_call`); a failed call keeps its estimate; migration `0009_spend_reservation` adds the `reserved` column; pytest | `fix/I2-rem-spend-reservation` |
| 2026-12-21 | `F4/F7-rem` | The signed marker records the drive's volume serial and a relocation candidate is dropped when the serial differs (an old copy on another drive is not mistaken for the real folder); assets expose `text_source` and the Hub shows an "Online only" label for `cloud_only` files; pytest | `fix/F47-rem-serial-label` |
| 2026-12-21 | `F2-rem` | One folder-guard rule (`services/folder_guard.py`) for adding and for startup; an already watched folder overlapping the app, `DATA_DIR`, models or backup place is paused with a `ROOT_UNSAFE_PAUSED` incident; routes reuse it; pytest | `fix/F2-rem-startup-pause` |
| 2026-12-21 | `E4-rem` | Readable vault originals are listed with their hold (`VAULT_ORIGINAL_HOLD_DAYS`, 7); after the hold the vault page offers removal, done only on a second click, limited to `vault_originals`, logged as `PERMANENT_PURGE`; pytest + vitest | `fix/E4-rem-vault-hold` |
| 2026-12-21 | `E2-rem` | Cloud-offloaded quarantined files are purged only after the cloud copy is re-checked (rclone) against the size/checksum recorded at offload; unreachable cloud, missing copy or differing checksum leaves the file out (preview and purge share `purge_check`); pytest | `fix/E2-rem-cloud-recheck` |
| 2026-12-21 | `C3-rem` | Open breakers now pause work: a database-outage failure re-queues the job after 60 s (file not marked ERROR), Redis-open defers the job 60 s, GPU OCR returns no text while open; pytest for each | `fix/C3-rem-breakers-pause` |
| 2026-12-21 | `A9-rem` | Inbox rail badge for files waiting on a cloud OK (`CLOUD_SEND` count), refreshed on load and on the `CLOUD_CONSENT_NEEDED` live event (the toast already shows every live event); vitest renders the app, checks the badge count and the toast | `fix/A9-rem-consent-badge` |
| 2026-12-21 | Docs & CI | Removed `docs/history/`, slimmed `STATUS.md`, `ARCHITECTURE.md`, and `ENGINEERING.md`, added CI markdown allowlist and single-update check in `check_pr_rules.py` | `docs/slim-and-enforce-rules` |
| 2026-12-21 | Plans | Consolidated planning docs into `Updates-Planned.md` and `Updates-Completed.md`; moved `AGENT_BOARD.md` to `tools/agent_board/README.md` | `docs/consolidate-plans` |
| 2026-12-21 | Resume docs | Added resume status to audit-fixes plan, updated merge-lock plan status, and synced `STATUS.md` pointers | `docs/update-plans-for-resume` |
| 2026-12-21 | Docs sync | Synced `STATUS.md`, `ARCHITECTURE.md` test count (`55`), and check results; released stale `agent-board` claims | `docs/sync-status-2026-12-21` |
| 2026-12-21 | `I1`/`I2`/`I4`/`I6`/`I8` | Capped to 2 concurrent cloud calls/process, hourly catch-up for missed daily jobs, 90-day incident cleanup, pinned `backend/constraints.txt` + `npm ci`, SETUP key note | `fix/I-priority3` |
| 2026-12-21 | `H1`–`H4` | Switched sorting to Claude Haiku first (DeepSeek backup), removed hardware names/RTX alias, set Node `>=22.12` checks, aligned `ARCHITECTURE.md` & `SETUP.md` | `fix/H-docs-alignment` |
| 2026-12-21 | `G1`–`G3` | Re-check files before move (`OUT_OF_DATE`), scope override destinations, 30-day proposal expiry, Inbox "Sort again", migration `0008_proposal_states` on live DB | `fix/G1-proposal-states` |
| 2026-12-21 | `F7` | Detect relocated watched folders via signed `.solid_root` marker and offer Dashboard "Update to …" with verified dump + single-transaction path update | `fix/F7-relocate-root` |
| 2026-12-21 | `D4` ops | Moved live PostgreSQL and Redis data to `DATA_DIR` after verified safety dump, keeping `.solid_runtime/pgdata.moved-2026-12-21` | `ops/d4-move-database` |
| 2026-12-21 | Migration | Applied Alembic migrations `0003`–`0007` to live DB after verified safety dump | `ops/migrate-0007` |
| 2026-12-21 | `F4`–`F6` | List-only skipping for cloud placeholders (`robocopy /XA:O` in backups) and signed `.solid_root` marker verification before scans | `fix/F4-online-only` |
| 2026-12-17 | `F2`–`F3` | Refuse unsafe watched folders on add (app/`DATA_DIR`/`MODELS_DIR`/backup) and enforce mandatory `.solid_*` ignore globs in watcher/reconciler | `fix/F23-folder-guard` |
| 2026-12-17 | `F1` | Default new watched folders to `local_only=True` and show cloud-sync folder warnings on Dashboard | `fix/F1-folder-defaults` |
| 2026-12-17 | `E1`–`E4` | 30-day quarantine purge min age, path containment, only-copy purge preview, `BACKUP_INCLUDE_QUARANTINE`, vault decrypt round-trip check | `fix/E1-purge-guards` |
| 2026-12-17 | `D3`–`D5` | Added `restore-check` (throwaway DB), `move-data` command, Dashboard DB-location warning card, and launcher cloud-sync warning | `fix/D3-restore` |
| 2026-12-17 | `D2` | Nightly verified DB dump beside the database (`db_snapshots`) even when no backup folder is configured | `fix/D2-db-safety-copy` |
| 2026-12-17 | `D1` | Added `DATA_DIR` setting for PostgreSQL and Redis data paths in `local_runtime.py` and launchers | `fix/D1-data-dir` |
| 2026-12-17 | `C3` | Added outage counting and single-incident-per-outage tracking for PostgreSQL, Redis, and GPU OCR | `fix/C3-outage-breakers` |
| 2026-12-17 | `C2` | Added 30-minute `stale_asset_sweep_job` (re-queue once at 2 h, then `ERROR` + `STALE_ASSET` incident) | `fix/C2-stale-sweep` |
| 2026-12-17 | `C1` | Added ARQ job retries (30 s / 2 min backoff) before marking asset `ERROR` with an incident | `fix/C1-job-retry` |
| 2026-12-17 | `B3` | Restricted `/ws` live-events WebSocket to Control Center origins | `fix/B3-ws-origin` |
| 2026-12-17 | `B2` | Bound local API to `localhost`/`127.0.0.1` (`TrustedHostMiddleware`) and required `X-Solid-Request` on mutations | `fix/B2-api-guard` |
| 2026-12-17 | `B1` | Added `X-Solid-Request: 1` header to all Control Center non-GET requests | `fix/B1-request-header` |
| 2026-12-17 | `A10` | Documented single privacy rule, file-name-only payloads, and image consent rules in `ENGINEERING.md` & `ARCHITECTURE.md` | `fix/A10-privacy-docs` |
| 2026-12-17 | `A9` | Added Inbox "Needs your OK" consent list (thumbnails + 3 choices) and `PRIVATE_CATEGORIES_STAY_LOCAL` switch | `fix/A9-cloud-consent-ui` |
| 2026-12-17 | `A8` | Implemented `CLOUD_SEND` proposal decision endpoint (Send / Keep local / Always keep folder local) | `fix/A8-cloud-consent-decide` |
| 2026-12-17 | `A7` | Blocked unreadable images (`<40` OCR chars) from cloud calls and grouped them into `CLOUD_SEND` proposals + `CLOUD_CONSENT_NEEDED` | `fix/A7-cloud-consent` |
| 2026-12-17 | `A6` | Added Alembic migration `0007_cloud_send_proposal` for `ActionType.CLOUD_SEND` | `fix/A6-cloud-send-enum` |
| 2026-12-17 | `A5` | Confirmed project chat uses shared privacy helper with regression tests | `fix/A5-chat-privacy` |
| 2026-12-17 | `A3b` | Applied `PRIVATE_CATEGORIES_STAY_LOCAL` rule to sorting and set local merge-lock rule in `AGENTS.md` | `fix/A3b-sorting-category` |
| 2026-12-17 | `A4` | Applied shared privacy helper and file-name-only payloads to duplicate comparison and expiry detection | `fix/A4-dup-expiry-privacy` |
| 2026-12-17 | `A3` | Switched sorting to full-text privacy check and file-name-only cloud payloads via `privacy.py` | `fix/A3-classify-privacy` |
| 2026-12-17 | `A2` | Added `PRIVATE_CATEGORIES_STAY_LOCAL` setting (default on) to config, runtime settings, and `.env.example` | `fix/A2-private-categories-setting` |
| 2026-12-17 | `A1` | Created `services/privacy.py` (full-text sensitivity check, user-scrubbed `cloud_filename`, category privacy helper) | `fix/A1-privacy-helper` |
| 2026-12-17 | Audit plan | Audited codebase and created chunked audit fix plan (`AGENTS.md` docs-first and auto-merge rules) | `audit-fix-plan`, `audit-decisions`, `audit-haiku-batches` |
| 2026-12-16 | `ML-1`–`4`,`ML-7` | Added `agent-board` merge lock, CI `tests/` run, `AGENTS.md` full checks + root `ruff.toml`, `trial_copy` lint fixes, no-rebase sign-off rule | `claude/project-thread-xostp0`, `ci-tools-tests`, `agents-md-full-check`, `claude/project-thread-dnzv1m`, `signoff-no-rebase` |
| 2026-12-16 | Trial tool | Built `tools.trial_copy` (SHA-256 verified copy-only sample generator) and real-file test plan | `claude/project-thread-ugdgbf` |
| 2026-12-14 | Setup & CI | Added `tools.machine_setup` (`machine-setup` branch), daily/on-demand CI schedule, executable `.githooks`, and live `agent-board` + Notion mirror | `claude/project-thread-3qnfga`, `claude/project-thread-lfa0w2`, `claude/project-thread-fs0vb6`, `feat/agent-board` |
| 2026-12-13 | UI & API keys | Added encrypted in-app API Keys setup + test UI and upgraded Vite/Vitest | `in-app-api-keys`, `upgrade-vite-vitest` |
| 2026-12-13 | Docs & portability | Reorganised docs (`AGENTS.md`, `SETUP.md`, `ARCHITECTURE.md`, `ENGINEERING.md`), native Docker-free runtime, any-PC portability, handover | `claude/project-thread-buu5o1`, `native-setup-autodetect`, `any-pc-portability`, `add-handover` |
| 2026-12-13 | Steps 3–9 | Built transcripts, smart search, workload control, AI sorting, duplicates, project chat, expiry reminders, adaptive backups/vault | `transcripts` .. `step9-backups`, `fix-backup-gaps` |
| 2026-12-12 | Steps 1–2 & UX | Built system check, scan/OCR reading, stop button, desktop shortcut, safer rules, CPU/cloud mode, folder removal, native DB/Redis | `no-docker` .. `system-check` |
| 2026-12-11 | Baseline | Built foundation (watcher, 3-stage dedup, `SafeExecutor`, search, LangGraph routing, Alembic, Control Center UI) | `Sequences 01-07`, `ui-reference-v2` |
