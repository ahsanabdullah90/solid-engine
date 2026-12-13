# Step 5 — Adaptive sorting (plan, agreed 2026-12-13)

Goal: every computer sorts new files the best way it can and falls back instead of failing:
**your rules → cloud AI (normal files only) → local AI → quick guess → Inbox.**
User decisions: "middle path" local AI (offered via an Install button, used only for private files and
for normal files when cloud AI is not available; never sorts on its own), Claude second opinion =
**Claude Haiku** (`claude-haiku-5-5`, $0.10 in / $0.50 out per 1M tokens), cloud keys added later by the user.

Branch: `step5-sorting` (main checkout). Rules: follow `AGENTS.md` (no `Reference/`, tmp_path tests,
thin routes, config in `config.py`, blocking work in `asyncio.to_thread`, safety invariants). **No new
Python/npm dependencies, no Alembic migration, no new `LinkSource` enum values** (it is a DB enum).
Do not commit; leave changes in the working tree. No live app runs; automated tests only.

## 1. Routing (`graph/nodes.py`, `graph/workflow.py`)
Order after `rule_fastpath` (unchanged) and `privacy_gate`:
1. MISSING → done (unchanged).
2. **Cache check** (section 5). Hit → `apply_or_propose` with the cached result.
3. Sensitive / `local_only` → `local_classify`.
4. Cloud allowed (any key set) → DeepSeek if its key is set, else Claude Haiku as the first pass.
5. No key → `local_classify`.

Fallbacks (new conditional edges):
- DeepSeek at the spend cap, circuit open, or any error → no result → `local_classify` (not a failed node).
- After DeepSeek: Claude key set AND (image OR 0.55 ≤ conf < 0.85) → Claude; else apply.
- Claude at cap / error / refusal → keep the DeepSeek result if there is one, else → `local_classify`.
- Record which method produced the result in state as `sort_method` ∈ {`rule`,`cache`,`deepseek`,`claude`,`local_ai`,`guess`};
  put it in proposal payloads (`method`) so the UI/tests can see it.

## 2. Local sorting (`graph/local_classifier.py`, `services/local_vlm_client.py`)
- `local_ai_ready()` → cheap check, cached 60 s: GET `{ollama_base_url}/api/tags` (2 s timeout) and the chosen model is pulled.
  Not ready → quick guess immediately (no 90 s timeout per file).
- Model choice `pick_local_model(profile)`: NVIDIA with ≥ 7.5 GB VRAM and CUDA ready → `local_vlm_model`
  (`qwen2.5vl:7b`, images allowed); otherwise new setting `local_text_model = "qwen2.5:3b"` (text only, ~1.9 GB).
- Text-model call: same `/api/chat` JSON payload without image, `num_ctx` 4096, preview[:3000], timeout 120 s, keep_alive "5m".
  Hold `workload.heavy_lock`; if `workload.check_guard` says blocked → quick guess instead.
- **Local AI never sorts on its own:** a `local_ai` result always becomes a LINK proposal (asset INBOX), even in auto
  approval mode. Source label stays `LinkSource.LOCAL_GPU`.
- **Quick guess** (`heuristic_local_classify`): cap confidence at 0.80 so it never auto-links; `sort_method="guess"`.
- Validate local output like cloud output (section 4).

## 3. Cloud clients (`services/llm_clients.py`, `services/cost_guard.py`, `config.py`)
- `claude_model` default → `claude-haiku-5-5`. Read the SDK syntax from the skill file
  `C:\Users\Ahsan Abdullah\AppData\Local\Temp\claude\bundled-skills\2.1.345\3239debd4a5eea3a5dda042afc84fd1a\claude-api\python\claude-api\README.md`
  (installed `anthropic` is 2.20.0). Haiku 5.5 rejects non-default `temperature` → **remove `temperature`**.
  Use `output_config={"effort": "low"}` (and structured JSON output via `output_config.format` if documented there),
  `max_tokens` 1024. `stop_reason == "refusal"` → no result.
- Images: open with Pillow, convert to RGB JPEG (or PNG if alpha), shrink so the long edge ≤ 1568 px, send with the
  right media type. Pillow cannot open it → send text only.
- DeepSeek: add `max_tokens=400`; keep `deepseek-chat`.
- Cost: rates keyed by model id (add `claude-haiku-5-5`: 0.10 / 0.50), falling back to the provider rate.

## 4. Output validation (shared helper)
One `normalize_classification(raw, candidates)`: must be a dict; `target_type` in PROJECT/CATEGORY/NONE;
`target_id` must match a candidate id (else NONE); confidence → float clamped 0–1 (bad value → 0.0);
`suggested_move_folder` string or None; `summary` ≤ 300 chars. Use it for DeepSeek, Claude and local.
Make `apply_or_propose_node` tolerate a non-numeric confidence.

## 5. Result cache (Redis, no DB change)
Key `solid_engine:sortcache:v1:{asset.sha256}:{candidates_fingerprint}` (sha1 of the sorted candidate
type/id/name/keywords/folder JSON), value = normalized result + method, TTL 30 days. Store only
`deepseek`/`claude`/`local_ai` results. No sha256 or Redis unavailable → skip silently. Use the project's
existing Redis helper (find it; do not add a client library).

## 6. System check + Install button (`services/system_check.py`, `services/addons.py`, frontend)
- Sorting module "now" text: "Your rules first. Normal files: cloud AI (Claude Haiku checks unsure ones) | local AI | quick guess.
  Private files: local AI | quick guess. Local AI only suggests; unsure files wait in the Inbox." (adapt to what is available).
- Improve steps: no key → "Add a DeepSeek or Claude API key to .env (used for normal files only)."; no local AI →
  Install button for new addon `local_ai`.
- Addon `local_ai` (same pattern as `transcription`, same confirm header): installed = Ollama reachable and model pulled.
  Steps: Ollama exe missing → on Windows `winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements`
  (other OS → clear error "Install Ollama from ollama.com, then press Install again"); not running → start `ollama serve`
  detached and wait ≤ 30 s; then POST `/api/pull` (stream) for the chosen model with progress in the step text.
  Description shows sizes ("Ollama about 1 GB + model about 2 GB").
- Frontend: show the Install button for `local_ai` the same way as transcription (reuse components).

## 7. Tests (unit / existing DB tests style; no network)
Routing for every key/sensitivity combination; DeepSeek error/cap → local; Claude refusal/cap → keeps DeepSeek or
goes local; Ollama not ready → guess without calling chat; local result in auto mode → proposal, not link;
guess capped below 0.85; cache hit skips all model calls; Claude request has no temperature, uses Haiku, image
≤ 1568 px; DeepSeek has max_tokens; normalize helper edge cases; system_check sorting text; local_ai addon steps
with mocked subprocess/HTTP; frontend test for the Install button if the UI changes. Update existing tests that
assumed the old Claude model or behaviour.

## 8. Docs (same change)
`docs/ARCHITECTURE_AND_GUIDE.md` (sorting chain, addon, env vars), `docs/TECH_STACK_REQUIREMENTS.md`
(Claude Haiku, `qwen2.5:3b`), `.env.example` (`CLAUDE_MODEL`, `LOCAL_TEXT_MODEL`), `docs/PLANNED_UPGRADES.md`
(Step 5 done → NEXT Step 6; Last Updated; test counts), `docs/MASTER_WIRING_CHECKLIST.md` Ollama line.
