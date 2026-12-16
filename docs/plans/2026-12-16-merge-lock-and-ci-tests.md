# Plan: merge lock, CI for tools tests, full-check command

Status: approved scope (owner's project instructions, 2026-12-16). Written by the Planner, 2026-12-16.
Frozen copy: the worker of chunk ML-1 commits this file to `docs/plans/2026-12-16-merge-lock-and-ci-tests.md` in its PR.

## Why

The project instructions set a merge sequence (take the merge lock, merge main into the branch, full check, merge, release). The lock does not exist yet, so until ML-1 merges, the Coordinator lets only one worker merge at a time. Also, the top-level `tests/` folder (agent_board, trial_copy, machine_setup: 29 tests, all pass locally on 2026-12-16) is not run by CI, and AGENTS.md section 7 lists no command for it.

## Decisions

- 2026-12-16, owner (project instructions): "The merge lock doesn't exist yet. Building it is the Planner's first chunk, and until then the Coordinator lets only one worker merge at a time."
- 2026-12-16, owner (project instructions): "Full check = the local backend and frontend test suites (the command is in AGENTS.md) plus UI checks if the UI changed. Windows is covered by the daily CI on main, and a failure there becomes a chunk."
- 2026-12-16, owner (project instructions): "A claim or lock with no heartbeat for 2 hours: the Planner reassigns it."
- Planner's reading (not an owner quote): the full check includes `python -m pytest -q tests` from the repo root once ML-3 lands. No new dependencies: pytest is already in the backend dev extras.

## Chunks (in order of risk)

### ML-1: merge lock on the agent board (heavy, Worker 1)

Files: `tools/agent_board/` (board.py, git_ops.py, __main__.py, config.py), `tests/agent_board/`, `docs/plans/AGENT_BOARD.md`, plus the frozen copy of this plan and STATUS.md.
Why heavy: concurrency (a race-safe lock shared by several agents) on live shared state (the `agent-board` branch).

What to build, stdlib only, reusing `_run_online_mutation` and its push-retry loop (that loop is what makes it race-safe):

1. Store the lock on the `agent-board` branch as `locks/merge.json`; no file means free. Fields: `holder` (agent), `agentName`, `pr`, `branch`, `takenAt`, `heartbeatAt`, `takenOverFrom`. Extend `git_ops.read_board_state` / `write_board_commit` to carry it, and keep `claims/`, `log.md` and the preserved workflow exactly as they are.
2. Commands under `python -m tools.agent_board merge-lock`:
   - `take --agent <A> --pr <N> [--branch] [--agent-name]`: refuse if held, naming the holder, PR and heartbeat age. Online only (offline: clear error, never pretend to hold it, as `claim` does).
   - `beat`: refresh `heartbeatAt` (holder's branch only).
   - `release [--reason]`: only the holder's branch, or `--pr <N>` matching the holder. Online only; on failure print a clear "lock still held, retry release" message. Do not queue it offline.
   - `status`: who holds it and since when, or free; marks amber when there is no heartbeat for 2 h (reuse the `working` amber threshold in config).
   - `takeover --agent <A> --pr <N> --reason <why>`: only when amber (no heartbeat for 2 h); records `takenOverFrom`.
   - Each take, release and takeover adds a `log.md` line.
3. `list` prints the merge-lock line at the top.
4. Notion: `notion_sync` must ignore `locks/` and keep working (add a test). No Notion row for the lock (not in scope).
5. Tests in `tests/agent_board/`, using the existing local bare-remote fixtures: take, refuse a second take, release, release by non-holder refused, amber after 2 h with a fixed clock, takeover refused when green and allowed when amber, race (two takes against the same fetched board: exactly one wins), claims and log untouched by lock operations.
6. Docs: a "Merge lock" section in `docs/plans/AGENT_BOARD.md` with the commands.

Done when: `python -m pytest -q tests` passes, `ruff check tools tests` and `ruff format --check tools tests` are clean, and a manual take, status and release against the real `agent-board` branch work (release it afterwards; the board's log keeps the trace).
Merging: this chunk merges without the lock it builds. The Coordinator gates it. After it merges, every merge uses `merge-lock take` / `release`.

### ML-2: CI runs the top-level tests folder (normal, Worker 2)

Files: `.github/workflows/ci.yml` and STATUS.md only.
No dependency on ML-1, so it can start now.

1. In the `backend` job (Linux) and the `windows` job, add a step after the backend install that runs `python -m pytest -q tests` from the repo root (override `working-directory` to `.` for that step on Linux, since the job defaults to `backend`). Name it "Tools tests (agent board, trial copy, machine setup)".
2. The tests need `git` with a user identity for the agent-board tests; check the fixtures set it, and if not, set `GIT_AUTHOR_*`/`GIT_COMMITTER_*` env vars for the step.
3. Verify once with an on-demand run on the branch (`gh api repos/ahsanabdullah90/solid-engine/actions/workflows/ci.yml/dispatches -f ref=<branch>`). If the Windows job fails on these tests, do not skip or mark them: park the chunk, log the failure, and tell the Planner (it becomes its own chunk).

Done when: the on-demand run is green on Linux and Windows, or the chunk is parked with the failure logged.

### ML-3: AGENTS.md full-check command and merge-lock steps (normal, Worker 2, after ML-1 and ML-2 merge)

Files: `AGENTS.md`, STATUS.md.
Waits for ML-1 (lock commands must exist) and ML-2 (same worker, sequence).

1. Section 7: add `python -m pytest -q tests` (repo root, uses the backend venv's Python: `backend\.venv\Scripts\python.exe -m pytest -q tests` on Windows, `backend/.venv/bin/python -m pytest -q tests` on Linux/macOS) and the matching `ruff check tools tests` line. Say CI runs it daily (ML-2).
2. Section 3, step 5: when the owner has approved merges, merge through the lock: `merge-lock take`, merge latest main into the branch, full check, merge the PR, `merge-lock release`; release before parking or while fixing a failed check.
3. Only these lines change. AGENTS.md changes only for owner rules; both items come from the owner's project instructions (quoted under Decisions).

Done when: the commands in the new lines were run once and pass.

## Not in this plan

- Rules stage 2: waits for the owner's real-file trial findings (`.local/trial-findings.md` on the owner's PC).
