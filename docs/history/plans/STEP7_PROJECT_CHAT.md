# Step 7 — Adaptive project chat (plan, 2026-12-13)

Goal: "Ask your projects" always answers at the best level the computer allows and falls back instead of failing:
**AI answer (local AI and/or cloud AI, cloud for normal files only) → else the best-matching passages (no AI).**
Private files never go to the cloud. Keep it cheap.

Branch: `step7-chat` (main checkout). Follow `AGENTS.md` (no `Reference/`, tmp_path tests, thin routes, config in
`config.py`, blocking work in `asyncio.to_thread`). **No new dependencies, no Alembic migration, no new enum values.**
Do not commit; leave changes in the working tree. No live app runs; automated tests only. Don't edit `.env`.

## 1. Which level answers (`services/project_rag.py` `decide_rag_provider` / `answer_scoped_question`)
Order for `provider="auto"`:
- **Private context** (any retrieved file private, see section 2) → local AI → passages.
- **Normal context, strong local AI** (`local_ai.current_model()` is the NVIDIA vision model, i.e. a capable GPU) →
  local AI → cloud → passages. Free and fast on such machines.
- **Normal context, otherwise** (no GPU, e.g. a laptop with the small text model) → cloud (Claude Haiku first: it is
  cheaper than DeepSeek; then DeepSeek) → local AI → passages. The small CPU model is slow, so it is the backup.
- `provider="local"` ("This computer only") → local AI → passages. Keep accepting `"deepseek"`/`"claude"` from old
  clients: treat them as "prefer this cloud first" for normal context only (private still forces local).
- Each level: cloud needs its key, `can_spend_cloud`, circuit breaker closed (use `services/circuit_breakers` like
  `llm_clients.py`); local needs `local_ai_ready(current_model())`. **Any error, timeout, refusal or cap → next level,
  never an HTTP 500.**

## 2. Privacy per file, before the prompt is built
- A retrieved chunk is private if: its root is `local_only`, `detect_sensitivity` matches the asset path/name/preview
  **or the chunk text itself**, or it is linked to a sensitive category (or the scope is a sensitive category).
- If any chunk in the context is private, the whole answer is local-only (cloud is skipped). Response says so.

## 3. Better retrieval, bounded context (`project_rag.py`)
- Combine vector and keyword chunk results with `reciprocal_rank_fusion` (`services/near_dedup.py`) instead of
  either/or; keep the asset-level and "latest files" fallbacks.
- New settings (`config.py`, `.env.example`): `chat_top_k` 6 (route max stays 12), `chat_max_context_chars` 12000
  (total, trim lowest-ranked chunks first), `chat_max_answer_tokens` 900.
- Cloud calls: Claude Haiku via `settings.claude_model`, no `temperature`, `max_tokens=chat_max_answer_tokens`
  (and `output_config={"effort": "low"}` the same way Step 5 did in `llm_clients.py`); refusal → next level.
  DeepSeek: add `max_tokens`. Record usage as today.

## 4. Local AI (`project_rag.py` `_ask_ollama`)
- Use `local_ai.current_model()` (not always `local_vlm_model`), text-only `/api/chat`, `num_ctx` 4096 (8192 if the GPU
  model), timeout 120 s, keep_alive as Step 5. Hold `workload.heavy_lock` (wait up to 20 s for a background job to
  finish, then go to the next level). The user is asking right now, so the idle guard does not apply to chat.
- Remove the `enable_local_gpu=False` special case: "local AI switched off" simply means local AI is not available.

## 5. Passages answer (no AI, always works)
- When no AI level is available: answer = "No AI is available for this question, so here are the passages that match
  best:" followed by the top passages (filename, page/heading, ~300-char snippet). Same citations list.
- Add a short `note` explaining why, e.g. "Private files are answered on this computer only, and local AI is not
  installed." / "Cloud AI is over today's spending limit." / "No AI is set up."

## 6. Response and cache
- Response adds `method` ∈ {`local_ai`,`claude`,`deepseek`,`passages`} and `note` (nullable). Keep `answer`,
  `model_used`, `is_private_local` (true when nothing left this computer), `citations`.
- Redis cache (pattern from `services/sort_cache.py`, silent when Redis is down): key on normalized question + scope +
  provider + the ids and sha256 of the context chunks; TTL 24 h; cache only AI answers.

## 7. Route (`api/routes_rag.py`)
- Stays `POST /api/chat/ask`, same request shape. Wrap so unexpected errors return the passages answer with a note
  rather than 500 where possible (keep 422 validation).

## 8. System check (`services/system_check.py` `_chat`)
Text from what is available, e.g.: "Private projects: local AI answers | shows the best-matching passages. Other
projects: cloud AI (Claude Haiku) | local AI | best-matching passages." Level: full = local AI + cloud key; else reduced.
Improve: install local AI (existing `local_ai` add-on, Install button) / add a Claude API key.

## 9. Frontend
- `components/ProjectChatDrawer.tsx`: provider choices become "Auto (private files stay on this computer)" and
  "This computer only". Remove "Local RTX 3070 Ti Only" and the DeepSeek/Claude choices. Under each answer show
  "Answered by Claude Haiku / DeepSeek / local AI on this computer / Best-matching passages (no AI)" plus the `note`.
  Show the "Stayed on this computer" badge only when `is_private_local` is true.
- `App.tsx` sidebar pod (lines ~253-257, ~538, ~555): stop inventing hardware. No GPU info → show "Processor only"
  (or the CPU/cloud mode text) and hide the VRAM bar instead of defaulting to "RTX 3070 Ti" and 8.0 GB.
- `api/client.ts` types: add `method`, `note`.

## 10. Tests (no network)
Level order for each case (private / GPU / laptop / provider=local / old provider values); cloud error, cap, refusal
and open breaker → next level; local not ready or lock busy → passages; private chunk detected from chunk text forces
local; context trimmed to the char cap; RRF merge; passages answer and note text; cache hit skips model calls; Claude
request has no temperature and uses `max_tokens`; DeepSeek has `max_tokens`; system_check `_chat` text; frontend: new
provider labels, "Answered by" line, sidebar without invented GPU. Update `test_project_rag.py` and
`test_cpu_cloud_mode.py::test_rag_sensitive_scope_skips_ollama_when_gpu_disabled` to the new behaviour.

## 11. Docs (same change)
`docs/ARCHITECTURE_AND_GUIDE.md` (chat section, response fields, settings), `.env.example`,
`docs/PLANNED_UPGRADES.md` (Step 7 done → NEXT Step 8; Last Updated; new Sequence entry; test counts),
`docs/TECH_STACK_REQUIREMENTS.md` if anything changes.
