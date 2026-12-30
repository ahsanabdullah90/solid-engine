# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `AV-GPL` | Settle the GPL libraries (x264, x265) inside the `av` wheel before the installer or any public release | Decided 2026-12-28 for 4E: the installer and releases never include `av`, so we distribute no GPL code; the Install button still fetches it from PyPI on the user's PC, which the owner's own use allows. 4E adds a test that the installer holds no `libx264` or `libx265` file. Putting transcription inside the installer, or a public release that offers it, needs a build without them (our own would be a second named licence exception in `docs/ENGINEERING.md`) |
| `CLOUD-PLACES` | Each watched folder needs its own place in the cloud (two folders can give two files one cloud path; the upload is refused then) | Part of phase 9 |
| `RESTIC-LARGE` | A first large backup may not finish: restic's exit code 3 (a file was in use) counts as failed and loses the snapshot id, and the 10 and 15 minute limits are too short | Phase 9: treat code 3 as partial and keep the id; set the limits for large first backups |
| `6G` | Urdu in scans: find a reader that reads Nastaliq; pass `eng+urd` to Tesseract only once Urdu reading is worth it | Measured: Tesseract reads Naskh well and Nastaliq badly; it reads English only today |
| `READ-SAY` | Tell the person on a screen when a file was not opened because its content is not what its name says ("This file is a program, not a PDF. It was not opened."); today only the log and the Upload refusal say so | Needs a place where a file's reading result is shown; `services/readers/kinds.py` gives the words |
| `8D-RULE-SCREEN` | A screen to make a rule with a move folder (today only a request to the API can) | Phase 8, step 8D |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after both Batch Z fix pull requests are merged; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
