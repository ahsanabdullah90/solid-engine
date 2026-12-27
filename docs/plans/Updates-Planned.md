# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `AV-GPL` | Settle the GPL libraries (x264, x265) inside the `av` wheel before the installer or any public release | Use a build without them, or run that part as a separate program (licence policy in `docs/ENGINEERING.md`) |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after both Batch Z fix pull requests are merged; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
