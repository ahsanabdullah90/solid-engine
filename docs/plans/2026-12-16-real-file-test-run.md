# Real-file test run

**Goal:** run Solid Engine end to end on copies of real files, on a real Windows PC, and write down what breaks or confuses, so the next fixes come from real use and not guesses.

**Owner's decision (2026-12-16):** test on real files before building anything new (Rules stage 2 waits).

## Safety: copies only

The app is never pointed at your original folders during this run.

- `python -m tools.trial_copy` copies a sample of your files into a separate **trial folder**. It only reads the source, never overwrites (`_1` suffix), checks every copy with SHA-256 and refuses a trial folder inside the source (or the other way round).
- Any project folder you create in the app for this run (its **canonical folder**) must also be inside the trial area, so approved moves only move copies.
- The list of copies (with their original paths) goes to `.local/trial-runs/<date-time>.csv`, which is never committed.

## Steps

### 1. Before you start

- Merge the open pull requests you are happy with, then pull `main` on the PC you will test on (see [AGENTS.md](../../AGENTS.md#2-start-of-every-session-sync-first)).
- Start the app with `SolidEngine.bat` and open **System Check**. Note each module's level (`full` / `reduced` / `off`).
- API keys are optional for the first pass. Do one pass without keys (local and plain methods only) and, if you want, a second pass with keys added on the **AI & GPU Pipeline** page.

### 2. Make the trial folder

Pick a folder with a realistic mix (documents, scans, photos, a few voice notes or videos). Preview first, then copy:

```powershell
python -m tools.trial_copy --from "D:\Documents" --to "D:\SolidTrial\normal"
python -m tools.trial_copy --from "D:\Documents" --to "D:\SolidTrial\normal" --go
```

Linux/macOS: `python3 -m tools.trial_copy --from ~/Documents --to ~/SolidTrial/normal --go`.

Defaults: at most 150 files and 1000 MB, files over 300 MB skipped, 5 files copied twice into `duplicate-check/` so the Duplicates screen has something to find. Change them with `--max-files`, `--max-mb`, `--max-file-mb`, `--duplicates`; `--seed 2` picks a different sample.

Optional private pass: copy a few private papers (ID card, bank statement) to `D:\SolidTrial\private` the same way.

### 3. Add the folders in the app

On **Command Center**, under **Watched Folders**, click **Add Watched Folder**:

- `D:\SolidTrial\normal`, with **Local only** off.
- `D:\SolidTrial\private` (if made), with **Local only** on.

Keep the approval mode on **manual** (the starting mode).

### 4. What to check

Work down the list and note anything wrong, slow or unclear. Times are worth noting too.

| Area | What to do | What should happen |
| --- | --- | --- |
| Scanning | Wait for the first scan | Every copied file appears; counts on the dashboard match the CSV |
| Reading scans | Open a few scanned PDFs and photos of paper | Text is found; search finds words from inside them |
| Transcripts | Search a word said in a voice note | The voice note is found (if the module is not `off`) |
| Search | Search for 5 things you know are there | The right files near the top |
| Sorting | Open **Inbox & Smart Rules** | Proposals make sense; nothing moved without your approval |
| Approving a move | Approve one move | File moves, the audit log on the same screen shows it, **Rollback** puts it back |
| Private files | Check the private folder's files | Marked private; today's cloud spend on **AI & GPU Pipeline** does not go up for them |
| Duplicates | Open **Duplicates & Diff** | The `duplicate-check/` copies are grouped with their twins; resolving one sends it to quarantine, not the bin |
| Expiry dates | Look for an ID card, passport or insurance copy | Its expiry date shows in the renewal alerts on **Command Center** |
| Chat | Ask 3 questions in **Ask Your Projects** | Answers cite the right files; private ones say nothing left the computer |
| Backups | Pick a backup folder outside the trial area, run a backup on **Backups & Restore** | It finishes and the restore drill passes |
| Moving or deleting outside the app | Rename one copy in Explorer, delete another | Renamed file is picked up; deleted one is marked missing, not dropped |
| Errors | Check the alert banner at the top | Any incident has a plain reason |
| Stop and start | Click **Stop app** on Command Center, start again | Everything comes back; nothing is scanned twice |

### 5. Write down what you find

Copy [`docs/templates/trial-findings.example.md`](../templates/trial-findings.example.md) to `.local/trial-findings.md` (never committed, so file names stay private) and add one line per problem. Then share the findings without private names: each real bug becomes a GitHub issue or a line under **Known gaps** in `STATUS.md`, and an agent fixes them one pull request at a time.

### 6. Clean up

Remove the trial folders from **Watched Folders** (this never touches disk), then delete `D:\SolidTrial` yourself if you no longer need it. They are copies, so nothing is lost.

## Files in this step

- `tools/trial_copy/` (run it as `python -m tools.trial_copy`) and `tests/trial_copy/`: the copy tool and its tests.
- `docs/templates/trial-findings.example.md`: the findings template.
- This plan, linked from **Planned** in `STATUS.md`.

## Out of scope

- No app code changes. Fixes come in their own pull requests after the run.
- No downloads. Add-ons are installed only if you click Install and agree.
