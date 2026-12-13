# Step 6 — Adaptive duplicates (plan, 2026-12-13)

Goal: every computer finds duplicates at the best level it can and falls back instead of failing:
**exact copies (always) → similar text (by meaning with the Smart search add-on, else shared words) →
similar photos → comparison: Claude Haiku (normal files) → local AI (if installed) → plain summary (no AI).**
Private files (`local_only` root or sensitive) never go to the cloud.

Branch: `step6-duplicates` (main checkout). Follow `AGENTS.md` (no `Reference/`, tmp_path tests, thin routes,
config in `config.py`, blocking work in `asyncio.to_thread`, zero hard deletes / SafeExecutor quarantine,
MISSING never purged). **No new dependencies, no Alembic migration, no new enum values.** Do not commit;
leave changes in the working tree. No live app runs; automated tests only.

## 1. Respect work levels (`watcher/reconciler.py`, `services/dedup.py`)
- List-only files (`WorkLevel.LIST`, e.g. Windows/program folders) must **not** be hashed for exact-duplicate
  checks: skip `detect_exact_duplicates` for them (and never use them as candidates that need hashing).
  Exact dedup still runs for `read`/`full` files.

## 2. Settings (`config.py`, `.env.example`)
Move hard-coded thresholds into settings with today's values as defaults: `near_text_similarity_cpu` (0.78),
`near_image_max_hamming` (4), `near_duplicate_limit` (5). Keep the per-embedding-model similarity in
`embeddings.py` but let it be overridden by an optional `near_text_similarity` setting (None = model default).

## 3. Similar photos without the O(n²) Python loop (`services/near_dedup.py`)
- Compare in PostgreSQL: Hamming distance via `bit_count(('x' || perceptual_hash)::bit(64) # ('x' || :h)::bit(64))`
  (PG16), filter `<= max_hamming`, exclude self and same sha256, order by distance, limit `near_duplicate_limit`.
  Guard against malformed/short hashes (only 16-hex-char values). Keep the result shape and group upsert.
- If the SQL path errors (e.g. SQLite in a test or old DB), fall back to the existing Python loop.

## 4. Similar text without embeddings (`services/near_dedup.py`)
- Today the shared-words fallback only looks at the 500 newest files. Instead pick candidates with the
  existing keyword search (`services/text_search.py` — reuse whatever full-text query Step 4 built), top 50,
  then apply the shingle Jaccard check. If that search is unavailable, keep the 500-newest fallback.

## 5. Catch-up sweep (`workers/arq_worker.py`)
- New `duplicate_sweep_job`: finds similar text/photos for files read before a better method existed
  (e.g. after the Smart search add-on is installed, or older files never compared). Process in batches of 200
  oldest-first using a Redis cursor key; each batch re-checks the workload guard (`_heavy_blocked` / `check_guard`,
  `heavy_lock`), stops when blocked or after a 4-minute budget, publishes nothing noisy. Cron: nightly (e.g. 02:30)
  plus once after an add-on install finishes if that hook is easy; skip when everything is paused.
- Store the cursor and the embedding model used, so a model change restarts the sweep.

## 6. Comparison with fallbacks (`api/routes_graph.py` diff route, `services/llm_clients.py`, new `services/duplicate_compare.py`)
- Route stays `POST /api/duplicates/{group_id}/diff`, but never fails just because a level is missing:
  1. If `group.diff_summary` exists and no member changed since (compare member `updated_at`/sha256 to a stored
     fingerprint inside the summary or a Redis key), return it (`method="saved"`).
  2. Privacy: check **all** members; any private member → no cloud for this group.
  3. Normal group + Claude key + under the spend cap → Claude Haiku (existing `compare_near_duplicates_with_claude`,
     no temperature, model from settings). Errors/cap/refusal → next level.
  4. Local AI ready (`services/local_ai.py`) → same prompt to the local model (text only; hold `heavy_lock`).
  5. Plain summary (no AI, always works): use `difflib` on the previews plus size, modified date, folder and
     filename differences → a short readable summary and a recommended keep (the group's canonical asset).
- Response includes `method` ∈ {`saved`,`claude`,`local_ai`,`plain`} and keeps `diff_summary`, `recommended_keep`,
  `rationale`. Compare the canonical member with up to 2 others (not only members[0] and [1]).
- Remove the 400/429/403 failures for "no key / cap / private" (they become fallbacks); keep 404 for a missing group.

## 7. System check (`services/system_check.py` `_duplicates`)
"Now" text built from what's available, e.g.: "Exact copies: yes. Similar text: by meaning | by shared words.
Similar photos: yes | missing. Comparison: Claude Haiku (normal files) | local AI | plain summary. List-only folders
are not checked." Level: full = meaning search + photos + (Claude key or local AI); else reduced. Improve steps:
install Smart search add-on; install local AI (existing `local_ai` add-on) or add a Claude key.

## 8. Frontend (`pages/DuplicatesPage.tsx`, `api/client.ts`)
- Rename the "Claude diff" button to "Compare with AI" (or "Summarise differences" when no AI is available — use
  the system report if easy, else just "Summarise differences"); show it for all match types including exact.
- Show the returned method in plain words under the summary ("Compared by Claude Haiku" / "by local AI" /
  "Plain comparison, no AI"). Remove the Privacy Gate 403 handling only if it is no longer reachable; keep a
  note "Private files are compared on this computer only".

## 9. Tests (no network)
List-only files are not hashed; SQL Hamming path (DB test, `RUN_DB_TESTS`) and Python fallback; keyword-candidate
text path and 500-newest fallback; sweep batches, cursor, guard stop; diff route: saved reuse, private → no
Claude call, no key → local AI or plain, Claude error → plain, plain summary content; system_check text;
frontend button label + method line. Update existing tests that expected 400/403/429 from the diff route.

## 10. Docs (same change)
`docs/ARCHITECTURE_AND_GUIDE.md` (duplicates section, endpoint behaviour, new settings, sweep job),
`.env.example`, `docs/TECH_STACK_REQUIREMENTS.md` if anything changes, `docs/PLANNED_UPGRADES.md`
(Step 6 done → NEXT Step 7; Last Updated; test counts; new Sequence entry).
