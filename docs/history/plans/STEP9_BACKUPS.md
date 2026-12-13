# Step 9 — Adaptive backups, vault, cloud sync (plan, 2026-12-13)

Goal: every computer gets the best option it has, falls back instead of failing, and says plainly what is off and why:
**backups: restic (versions + encryption) → Windows built-in copy (robocopy; rsync elsewhere) → off with the reason;
vault: AES-256 (always) or age; cloud: rclone → a cloud drive's sync folder on this PC (OneDrive/Google Drive/Dropbox)
→ off with the reason.** Never break safety rules: zero hard deletes, hash-verified moves, MISSING never purged,
private files never leave the PC unencrypted.

User decisions (2026-12-13):
1. **Backup place:** the user picks it later. Backups stay off with a clear message and a "Choose backup folder"
   setting until then (no default folder).
2. **restic:** offer an Install button. The app creates the restic password, protects it with the Windows login
   (DPAPI), and shows it **once** as a recovery key for the user to write down.
3. **Private folders** (`local_only` roots) to a cloud target: only inside an encrypted restic backup; otherwise
   skipped, and the page says so. Local drive/USB targets copy them as-is.
4. **Vault shred:** remove it. Sealing always moves the original into the recoverable quarantine.

Branch: `step9-backups` (main checkout). Follow `AGENTS.md`. **No new Python/npm dependencies** (DPAPI via `ctypes`),
**no Alembic migration, no new enum values.** Do not commit; leave changes in the working tree. No live app runs; tests
use tmp_path and mocked subprocesses only (never run real robocopy/restic/rclone/winget, never touch real user folders).
Don't edit `.env`.

## 1. Backup place setting (`services/backup_runner.py`, runtime settings, `api/routes_backup.py`)
- Store the chosen folder as a runtime setting (same mechanism as the daily spend cap: `get_runtime_value` / AppSetting);
  it overrides `BACKUP_TARGET_DIR` from `.env`. `PATCH /api/backup/target` `{path}`: must be an absolute existing
  writable folder (or an `rclone` remote like `name:path` when rclone is installed), must not be inside a watched root
  or inside the app folder; 422 with a plain reason otherwise. Empty path = backups off.
- `GET /api/backup/target/suggestions`: other fixed/removable drives with free space, and detected cloud-drive sync
  folders (env `OneDrive`, `OneDriveConsumer`, `OneDriveCommercial`; `~/Google Drive`, `G:\My Drive`; `~/Dropbox`).
  Detection only, read-only.

## 2. One best-tool selector (`services/backup_runner.py`)
- `choose_backup_method(profile, target)` → `restic` (installed and repository ready) | `robocopy` (Windows) / `rsync`
  (elsewhere) | `rclone_copy` (target is an rclone remote) | `off` with reason. Used by the runner, system_check and the UI.
- Folders to back up: ACTIVE projects' `canonical_folder` **plus** watched roots (not list-only/system folders;
  respect work levels: skip `list`/`skip` roots).
- Private (`local_only`) roots/folders: cloud target (rclone remote or a cloud sync folder) → included only when the
  method is restic; otherwise skipped and listed in the result as "skipped: private folder, cloud target without
  encryption".
- A missing tool for the target type → next method, never a hard failure; nothing available → `off` with reason.
- After robocopy/rsync/rclone copy: verify — size + modified-time for all copied files, sha256 for a sample of 20
  (plus every file < 1 MB up to 200) → result lists mismatches; mismatches create an incident, not a silent pass.
- Never use mirror/sync/delete flags (keep robocopy `/E`, rclone `copy`).

## 3. restic setup with recovery key (`services/backup_runner.py`, new `services/secret_store.py`, routes, add-on)
- `secret_store`: Windows → DPAPI (`CryptProtectData`/`CryptUnprotectData` via `ctypes`, current-user scope);
  other OS → file with 0600 permissions. Stored under the app's runtime folder (`.solid_cache/secrets/`, gitignored),
  never in the DB or logs.
- `POST /api/backup/restic/setup` (header `X-Solid-Confirm: setup`): needs a backup place and restic installed;
  repository = `<target>/solid-engine-restic` (or `rclone:<remote>/solid-engine-restic`); generates a 6×5-character
  recovery key, `restic init` with it (pass the password via the `RESTIC_PASSWORD` env of the subprocess, never on the
  command line or a temp file), stores it with `secret_store`, returns the key **once**. Repeat calls when already set up
  → 409. `.env` `RESTIC_REPOSITORY`/`RESTIC_PASSWORD_FILE` still win when set.
- New add-on `restic` in `services/addons.py` (winget `restic.restic`, about 30 MB; other OS → clear message), and
  `rclone` (winget `Rclone.Rclone`, about 60 MB; note that `rclone config` is still needed for a cloud account).
  Same confirm header and progress pattern as `local_ai`.

## 4. Database dumps (`backup_runner.py`, `backup_schedules.py`) - updated by the user 2026-12-13
- After a dump, write its sha256 and verify it (`pg_restore --list` via the `local_runtime` helper, shared `DB_CONTAINER`
  constant, not a hard-coded name) **before** pruning. Pruning keeps the newest N dumps (setting **"Database copies to keep"**,
  default 14, allowed 1-365, stored in `app_settings` key `backup_keep_db_copies`, `PATCH /api/backup/settings`, 422
  outside the range) and **deletes** older dumps and their `.sha256`, only after the newest dump verified. If verification
  fails nothing is deleted and an incident (`BACKUP_DB_DUMP_UNVERIFIED`) is recorded. These are the app's own redundant
  database copies, not user files, so the zero-hard-delete rule does not apply (noted in code and in the architecture guide).
- Backup size: `GET /api/backup/status` returns `sizes` (database copies count + bytes from `db_snapshots`; file backup
  bytes: robocopy/rsync = sum of files in `projects/` and `roots/`, restic = `restic stats --mode raw-data --json`,
  rclone remote = `rclone size --json`; otherwise "not measured" with a reason), computed in a thread, cached 10 minutes.
- The rclone stage folder is an absolute path under the app's `.solid_cache/backup_stage/`; the staged copy (a duplicate the
  app made) is removed only after `rclone copy` and `rclone check` both succeed.
- The restore drill uses the same shared container constant and the restic repository of the chosen place.
## 5. Scheduling and workload (`backup_schedules.py`, `workers/arq_worker.py`)
- Backup runs respect "Pause everything" and the workload guard (battery, busy). Blocked → not run now; the slot is
  retried on the next 5-minute tick for up to 3 hours, then recorded as missed with the reason (claim the slot only
  when the run actually starts). One run at a time (an in-process lock; a still-running run makes the next tick skip and the run endpoints return 409).
- Remove the unused `nightly_backup_job` (the schedules rows replaced it) if nothing references it.

## 6. Vault (`services/personal_vault.py`, `api/routes_vault.py`, `PersonalVaultPanel.tsx`)
- Remove shred: drop `secure_shred_file` use and the `confirm_token` path; the API rejects shred requests with 422
  "Shredding was removed; originals go to quarantine". Remove it from the UI.
- Moving the original into quarantine becomes hash-verified (hash before, hash after at the destination).
- `unseal overwrite=True`: move the existing file to quarantine first (hash-verified), never clobber.

## 7. System check (`services/system_check.py`)
- Detect also `7z` and `winget` on PATH (informational). Profile gains the chosen backup place, whether restic is set up,
  and detected cloud sync folders.
- `_backups`: off = no backup place ("Choose a backup folder on the Backups page"); full = restic set up; reduced =
  built-in copy only ("keeps only the latest version") → addon `restic`. Mention the private-folder rule when the target
  is a cloud.
- `_cloud`: rclone configured → full; rclone missing but a sync folder exists → reduced ("Copy to your OneDrive folder;
  OneDrive uploads it") → addon `rclone`; neither → off with the reason.
- `_vault` unchanged (always full).

## 8. Frontend (`pages/BackupsPage.tsx`, `api/client.ts`)
- "Backup place" card: current folder, a path input with the suggestions list, Save (shows the 422 reason inline); a number input "Database copies to keep" with Save; a "Backup size" line (e.g. "Database copies: 14, 2.1 GB · Files: 38.4 GB", or "not measured (reason)").
- "How backups run" line from the selector (e.g. "restic: keeps versions, encrypted" / "Windows copy: latest version
  only" / "Off: choose a backup folder"), plus skipped private folders.
- restic Install button (add-on) and "Set up versioned backups" → modal that shows the recovery key once, with a
  "Copy" button and a required "I have written it down" checkbox before closing.

## 9. Tests (mocked subprocess/ctypes/winget; tmp_path only)
Selector for every combination; private folders skipped for cloud unless restic; verification finds a mismatch →
incident; prune moves (never unlinks) and only after the new dump verifies; stage path absolute + cleaned; guard/pause
defers and retries; no overlap; target PATCH validation (inside a watched root, missing, not writable, rclone remote);
suggestions detection; secret_store round-trip (DPAPI mocked; POSIX permissions); restic setup returns the key once,
409 on repeat, password only in env; vault shred rejected, verified quarantine move, unseal never clobbers;
system_check texts/levels (update `test_bare_computer_still_runs_every_core_module` etc.); add-ons restic/rclone steps;
frontend backup place save, recovery-key modal, vault without shred. Update `test_backup_runner.py::test_prune_old_snapshots_keeps_latest`
and `test_personal_vault.py::test_shred_requires_explicit_confirm_token` to the new behaviour.

## 10. Docs (same change)
`docs/ARCHITECTURE_AND_GUIDE.md` (backups/vault/cloud sections, endpoints, settings, safety notes),
`.env.example` (comment that the Backups page setting overrides `BACKUP_TARGET_DIR`), `docs/TECH_STACK_REQUIREMENTS.md`
(restic/rclone as optional installs), `docs/PLANNED_UPGRADES.md` (Step 9 done; adaptive modules complete; Last Updated;
new Sequence entry; test counts; NEXT = what remains, e.g. `P3-4` personal setup).
