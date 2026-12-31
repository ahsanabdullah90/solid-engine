# Updates Planned

Claim on `agent-board`, branch from `main`, run [`AGENTS.md`](../../AGENTS.md#7-checks) checks before and after merging, then move the completed row into [`Updates-Completed.md`](Updates-Completed.md) (newest first).

## Ready (pick next)

| ID | Update | How (files / approach / checks) |
| --- | --- | --- |
| `AV-GPL` | Settle the GPL libraries (x264, x265) inside the `av` wheel before the installer or any public release | Decided 2026-12-28 for 4E: the installer and releases never include `av`, so we distribute no GPL code; the Install button still fetches it from PyPI on the user's PC, which the owner's own use allows. 4E adds a test that the installer holds no `libx264` or `libx265` file. Putting transcription inside the installer, or a public release that offers it, needs a build without them (our own would be a second named licence exception in `docs/ENGINEERING.md`) |
| `INTAKE-PUBLIC` | A way to end "stays private" for one file that left an intake folder | A clear "no longer private" step with a warning that names cloud AI |
| `NEW-PC-PLACES` | Before folders can be found again on a new computer (new-PC PR 3): a database loaded there keeps its folder ids and upload records, so both computers would use one cloud place | Give a found folder a cloud place of its own, or prove the old computer no longer uploads there |
| `E2E-CLOSE` | The Windows end-to-end step "close the window" once found the app still running after 30 s (run 52816530118, passed when run again). The log could not show why; the look at the parts now ends as soon as a stop is asked for, and the log notes the moment Windows asks | If it fails again, read supervisor.log for "Windows asked the app to close" before running it again |
| `CLONE-BACK` | A guided way back after an update for a git-clone install | One command that uses the copy made before the update: load it into a new database, check it, then switch, keeping the newer database under its own name. Before the yes it says what would be lost and lists files moved since. Refuses while the app runs or when space is short. Plan first |
| `6G` | Urdu in scans: find a reader that reads Nastaliq; pass `eng+urd` to Tesseract only once Urdu reading is worth it | Measured: Tesseract reads Naskh well and Nastaliq badly; it reads English only today; RapidOCR's Arabic-script model is unmeasured until its download host is allowed |

## Waiting on owner

| ID | Update | Decision / trigger needed |
| --- | --- | --- |
| `ML-6` | Protect `main` branch on GitHub (`pr-rules` required, no force-push/delete) | Owner GitHub repo setting (or `gh api` with admin token). |
| `Real-file test` | Run Solid Engine end to end on copies only (`python -m tools.trial_copy`) | Runs after both Batch Z fix pull requests are merged; log findings to gitignored `.local/trial-findings.md`. |
| `Rules stage 2` | Suggest SmartRules from similar file content (suggest-only at first) | Waits for real-file test findings; ask before downloading smart-search add-on. |
