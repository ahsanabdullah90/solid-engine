# Step 8 — Adaptive expiry dates (plan, 2026-12-13)

Goal: the app finds expiry and renewal dates (passports, IDs, insurance, warranties, leases, contracts, subscriptions)
on its own, at the best level the computer allows, and falls back instead of failing:
**AI reading (cloud Claude Haiku for normal files; local AI for private files and as backup) → date patterns.**
Private files never go to the cloud. Your own corrections are never overwritten. Keep it cheap.

Branch: `step8-expiry` (main checkout). Follow `AGENTS.md` (no `Reference/`, tmp_path tests, thin routes, config in
`config.py`, blocking work in `asyncio.to_thread`). **No new dependencies, no Alembic migration, no new enum values.**
Do not commit; leave changes in the working tree. No live app runs; automated tests only. Don't edit `.env`.

## 1. Runs automatically (`workers/arq_worker.py`, `services/expiry_tracker.py`)
- After text extraction in `extract_and_embed_job`, for files at work level `read` or `full` (never `list`/`skip`),
  call a new `detect_expiry_for_asset(db, asset)`. Never let it fail the job (log and continue).
- Pattern level always runs (cheap). The AI level runs only for files that **look like expiry documents** (document-type
  hints in the filename/text: passport, ID/identity card, licence/license, insurance/policy, warranty/guarantee, lease,
  contract/agreement, subscription, membership, visa, permit, certificate, registration) — this keeps AI cost down.
- Skip AI when the result for this content is cached (Redis, `services/sort_cache.py` pattern: key on sha256, 30 days,
  silent when Redis is down).

## 2. Levels and privacy (`services/expiry_tracker.py`)
- Private file = root `local_only`, or `detect_sensitivity` (graph/nodes.py) matches, or document type is passport/ID/
  visa (always treated as private).
- Normal file: Claude Haiku (key set, `can_spend_cloud`, breaker closed; same call style as
  `llm_clients.compare_near_duplicates_with_claude`: no temperature, small `max_tokens` ~300, `effort` low, refusal →
  next level, `record_usage`) → local AI → patterns.
- Private file: local AI → patterns.
- Local AI: `local_ai.current_model()` + `local_ai_ready`; images only if `supports_images(model)`; hold
  `workload.heavy_lock` and respect `check_guard` (background work: if busy, skip AI, use patterns, and leave the file
  for the next read). Replace the old direct `local_vlm_model` call.
- Claude for normal **images** (e.g. a photographed warranty card): send the image shrunk to ≤ 1568 px (reuse Step 5's
  helper in `llm_clients.py`). Private images only go to local AI.
- AI prompt asks for JSON: `{"expires_on": "YYYY-MM-DD" | null, "document_type": ..., "title": ..., "evidence": "<short quote>"}`;
  validate strictly (real date, year 2000–2100, evidence must appear in the text when text exists); invalid → next level.

## 3. Better date patterns (no AI, always works)
- Look at all the text: the preview plus the file's `AssetChunk` texts when they exist (not only the first 4000 chars).
- More keywords: valid to/through/till, good until/thru, expiry/exp./expires (alone), end date, renews on, renewal due,
  next renewal, cover ends, coverage until, term ends.
- More date shapes: "12th March 2027", "March 2027" and "03/2027" (→ last day of that month), two-digit years → 20xx.
  Keep day-first for numeric dates, but if the first number is > 12 or the second > 12, decide unambiguously.
- Reject dates labelled as issue/birth/DOB/signed/dated/effective-from when they are the nearest label.
- Several candidates → pick the latest date that has an expiry keyword; give the snippet around it.

## 4. Never overwrite the user (`expiry_tracker.py` upsert)
- If the existing row for the asset is `verified_by_user`, `DISMISSED` or `RENEWED`, do not change it.
- Otherwise update only when the newly found date differs; keep one row per asset.

## 5. Reminders
- Daily job (cron ~08:00) `expiry_reminder_job`: for ACTIVE rows where `days_remaining <= reminder_days_before`
  (and at the 30-day and 7-day marks, and on the day it expires), publish one event per row per mark
  (`publish_event`, existing event pattern), deduplicated with a Redis key. No new notification channel.

## 6. API (`api/routes_expiry.py`, thin) and frontend
- New `PATCH /api/expiries/{id}` to correct `expires_on`, `title`, `document_type`, `reminder_days_before`
  (sets `verified_by_user=True`). Keep existing routes; the scan route uses the new detector and returns `method`
  (`claude`/`local_ai`/`patterns`/`none`).
- `RenewalAlertsPanel.tsx`: move fetches to `api/client.ts` methods; add "Edit date" inline (date input + save) and
  keep Renewed/Dismiss. Show "You checked this" for verified rows.

## 7. System check (`services/system_check.py` `_expiry`)
Text from what is available, e.g. "Dates written in the text: always. AI reading: Claude Haiku for normal files |
local AI for private files and scans | not available." Level: full = local AI (scans/private) + Claude key; reduced
otherwise. Improve: install local AI (Install button), add a Claude API key.

## 8. Tests (no network)
Pattern cases (new keywords, ordinals, month-year, two-digit years, issue/birth rejection, latest-of-several, chunk
text); level order normal/private/passport; Claude error/cap/refusal → local → patterns; local not ready or guard busy
→ patterns; AI answer with fake evidence rejected; cache hit skips AI; verified/dismissed rows not overwritten; job
hook only for read/full; reminder job marks + dedup; PATCH route (DB test in `test_api_routes.py` with RUN_DB_TESTS);
system_check text; frontend panel edit flow. Update `test_system_check.py` expectations if text/levels change.

## 9. Docs (same change)
`docs/ARCHITECTURE_AND_GUIDE.md` (expiry section, endpoints, jobs), `docs/PLANNED_UPGRADES.md` (Step 8 done → NEXT
Step 9; Last Updated; new Sequence entry; test counts), `.env.example` only if new settings are added.
