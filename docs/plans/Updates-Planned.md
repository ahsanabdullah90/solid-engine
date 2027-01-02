# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `AV-GPL` | Settle the GPL libraries (x264, x265) inside the `av` wheel before the installer or any public release | Decided 2026-12-28 for 4E: the installer and releases never include `av`, so we distribute no GPL code; the Install button still fetches it from PyPI on the user's PC, which the owner's own use allows. 4E adds a test that the installer holds no `libx264` or `libx265` file. Putting transcription inside the installer, or a public release that offers it, needs a build without them (our own would be a second named licence exception in `docs/ENGINEERING.md`) |
| `BACKUP-RACE` | A plain backup overwrites a file that changed between its look and the copy, without keeping a version | Known and accepted; the next run keeps versions again |
| `MOVE-CUT-NAMES` | On Linux and macOS, finish or undo a half-done move or seal at the next start | `services/executor.py`, `rename_new`; Windows renames in one step and is not affected |
| `BACKUP-SLOT-SAY` | After a stop in the middle of a backup, say that the slot frees itself within 10 minutes | `modules/backups/runner.py`, `BUSY_MESSAGE` |
| `ORIGIN-ONLY` | Treat a request with an `Origin` but no `Sec-Fetch-Site` header as coming from another site | `main.py`, `from_another_site`; changes still need the app's own header |
| `GOBACK-PAUSE-SAY` | After going back a version the Workload page can say "Paused by you" while nothing is paused | `services/workload.py` |
| `DUP-MISSING` | The duplicates list can show a group one of whose files is missing | Resolving it is already refused |
| `CLOUD-WRAP` | rclone names that wrap another name: say what they rest on | A `crypt`, `union` or similar name is taken as a cloud; show what it is laid over without reading rclone's settings, which hold secrets |
| `E2E-CLOSE` | The Windows end-to-end step "close the window" once found the app still running after 30 s (run 52816530118, passed when run again). The log could not show why; the look at the parts now ends as soon as a stop is asked for, and the log notes the moment Windows asks | If it fails again, read supervisor.log for "Windows asked the app to close" before running it again |
| `6G` | Urdu in scans: find a reader that reads Nastaliq; pass `eng+urd` to Tesseract only once Urdu reading is worth it | Measured: Tesseract reads Naskh well and Nastaliq badly; it reads English only today; RapidOCR's Arabic-script model is unmeasured until its download host is allowed |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `CLOUD-COPY` | On a PC with a loaded database, copy files inside the cloud from the old place into its own, so their local space can be freed | It writes to the cloud and is not needed for safety: owner yes needed |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after both Batch Z fix pull requests are merged; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
