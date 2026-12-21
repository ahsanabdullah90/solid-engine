# Plan: merge lock, CI for tools tests, full-check command

Status: `ML-1`, `ML-2`, `ML-3`, `ML-4`, and `ML-7` are merged on `main`; `ML-5` is obsolete (the Claude project was removed); `ML-6` (protect `main` on GitHub) remains parked on the owner. Written by the Planner, 2026-12-16.
Frozen copy: the worker of chunk ML-1 commits this file to `docs/plans/2026-12-16-merge-lock-and-ci-tests.md` in its PR.

## Why

The project instructions set a merge sequence (take the merge lock, merge main into the branch, full check, merge, release). The lock does not exist yet, so until ML-1 merges, the Coordinator lets only one worker merge at a time. Also, the top-level `tests/` folder (agent_board, trial_copy, machine_setup: 29 tests, all pass locally on 2026-12-16) is not run by CI, and AGENTS.md section 7 lists no command for it.

## Decisions

- 2026-12-16, owner (project instructions): "The merge lock doesn't exist yet. Building it is the Planner's first chunk, and until then the Coordinator lets only one worker merge at a time."
- 2026-12-16, owner (project instructions): "Full check = the local backend and frontend test suites (the command is in AGENTS.md) plus UI checks if the UI changed. Windows is covered by the daily CI on main, and a failure there becomes a chunk."
- 2026-12-16, owner (project instructions): "A claim or lock with no heartbeat for 2 hours: the Planner reassigns it."
- 2026-12-16, owner, accepting every fix in `audit/instructions-2026-12-16.md` (the project instructions were updated to match): "all"
  - From it, for this plan: AGENTS.md drops rebase and force-push for merging main in (audit 2), says when an agent may merge and that merges use a merge commit (audit 1, 10), sign-off names the agent's actual model (16), and claims pass `--agent-name` (17); the Daily CI check reports failures to the Planner instead of opening fix PRs (4); `main` gets branch protection, which the owner approved as a settings change (11); the plan's last chunk refreshes the frozen plan copy (18).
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

### ML-3: AGENTS.md full-check command, merge-lock steps and the audit fixes (normal, Worker 2, after ML-1, ML-2 and ML-4 merge; merges last)

Files: `AGENTS.md`, new root `ruff.toml`, formatting-only changes in `tools/` and `tests/`, STATUS.md.
Waits for ML-1 (lock commands must exist), ML-2 (same worker, sequence) and ML-4 (the new ruff line must pass).

1. Section 7: add `python -m pytest -q tests` (repo root, uses the backend venv's Python: `backend\.venv\Scripts\python.exe -m pytest -q tests` on Windows, `backend/.venv/bin/python -m pytest -q tests` on Linux/macOS) and the matching `ruff check tools tests` line. Say CI runs it daily (ML-2).
2. Section 3, step 5: when the owner has approved merges, merge through the lock: `merge-lock take`, merge latest main into the branch, full check, merge the PR, `merge-lock release`; release before parking or while fixing a failed check.
3. Root ruff config (Planner's decision, 2026-12-16, after Worker 3 found that `tools/` and `tests/` lint on ruff's defaults, 88 columns): add `ruff.toml` at the repo root containing only `extend = "backend/pyproject.toml"`, so the whole repo uses the backend's one set of rules (100 columns, same rule list). Then run `ruff check tools tests` and `ruff format tools tests` with the backend venv's ruff and commit any formatting changes in the same PR (formatting only). The AGENTS.md line from step 1 then checks against the same rules as the backend.
4. From the owner's 2026-12-16 "all" (see Decisions), in the same PR:
   - Section 3, step 4: replace `git rebase origin/main` and `git push --force-with-lease` with `git fetch origin`, `git merge origin/main`, re-run the checks, normal `git push`. Never rebase or force-push. In a STATUS.md conflict, keep both sides.
   - Section 3, step 5: replace "The owner merges ... unless the owner says so" with: an agent may merge an approved PR, meaning the PR of a queued chunk from an approved plan, with the checks green, plus an Auditor "pass" in `audit/pr-<N>.md` when it is a heavy chunk built by Worker 2 or 3. Merge through the merge lock, with a merge commit (never squash or rebase). Anything else: the owner merges.
   - Section 3, step 2: claims pass `--agent-name "<thread name>"` (for example "Worker 1").
   - Section 4: agents sign as their actual model, for example `Claude Sonnet 5.5 (agent)`.
   - Section 7: the daily check reports a failing run to the Planner, which queues a fix chunk (it no longer opens its own pull request).
   - Refresh the frozen copy `docs/plans/2026-12-16-merge-lock-and-ci-tests.md` from this working plan (this is the plan's last chunk).
5. Only these AGENTS.md lines change. AGENTS.md changes only for owner rules; both items come from the owner's project instructions (quoted under Decisions).

Done when: the commands in the new lines were run once and pass.

### ML-4: lint and format fixes in trial_copy (normal, Worker 3)

Added 2026-12-16 after Worker 1 found these on main (not caused by ML-1; see logs/worker-1.md).
Files: `tools/trial_copy/`, `tests/trial_copy/`, STATUS.md. No clash with ML-1 or ML-2. ML-3 waits for it, because ML-3 adds `ruff check tools tests` to AGENTS.md.

1. `ruff check tools tests` flags DTZ005 at `tools/trial_copy/__main__.py:95` (`datetime.now()` without a time zone). Pass a time zone; keep the folder or file name it produces the same in local time if that is what the user sees (check the test and the trial plan's wording before changing it).
2. `ruff format tools tests` reformats 3 files in `tools/trial_copy` and `tests/trial_copy`. Formatting only, no behaviour change.

Done when: `ruff check tools tests` and `ruff format --check tools tests` are clean (backend venv's ruff) and `python -m pytest -q tests/trial_copy` passes.

### ML-5: Daily CI check reports to the Planner (normal, Worker 3)

Added 2026-12-16 (owner's "all", audit fix 4). No repo files.
1. Update the scheduled task "Daily CI check" (08:17 PKT) so that on a failed daily run it does not open a pull request. It reports the run link, the failing job and step, and whether the same check also fails on main's previous run, to the Planner thread (Planner thread id: cmsg_015pAAXYr9qBEyGRBRdNNdZSGRgshRMopzsW6wNkgxbCWF), and stays silent on success or skipped runs. Keep the schedule and everything else as it is.
2. If the trigger cannot be edited from a thread, write the new prompt to `/mnt/project-files/notes/daily-ci-check-prompt.md` and log that the owner must paste it (same as the Notion snapshot prompt earlier).
Done when: the trigger shows the new prompt (or the note exists and the owner is told), logged in logs/worker-3.md.

### ML-6: protect main on GitHub (heavy, Worker 1, after PR 11 merges)

Added 2026-12-16 (owner's "all", audit fix 11; the owner approved this settings change). Security and settings, so heavy. No repo files except STATUS.md (Now: "main is protected").
1. Read the current settings first: `gh api repos/ahsanabdullah90/solid-engine/branches/main/protection` (expect 404) and save the output in the worker log.
2. Set protection on `main` with `gh api -X PUT repos/ahsanabdullah90/solid-engine/branches/main/protection`: require a pull request (0 approving reviews, so agents can merge approved PRs), required status check `pr-rules` with `strict: true` (branch must be up to date, which matches "merge latest main in"), `allow_force_pushes: false`, `allow_deletions: false`, `enforce_admins: false` (so the owner keeps an emergency path), no push restrictions. Touch only `main`; leave `agent-board` and `machine-setup` alone (tools push to them directly).
3. Check: the protection read-back matches; the next PR shows `pr-rules` as required.
4. If the token lacks admin rights (403), park it and log the exact settings for the owner to set under Settings > Branches.
Done when: read-back matches, logged with the before and after output.

## Not in this plan

- Rules stage 2: waits for the owner's real-file trial findings (`.local/trial-findings.md` on the owner's PC).
