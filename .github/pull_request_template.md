## What and why

<!-- One goal per pull request. What changed, and why. -->

## Tests

<!-- New or changed tests and what they prove. For a fix, name the test that failed before it. If there are none, say why. -->

## Documents

<!-- Which documents changed, or why none needed to. AGENTS.md section 1 says which file holds what. -->

## Decision record

<!-- If this adds, replaces or removes a major part of the stack, or reverses a record: link the docs/adr/ record (start from docs/adr/template.md). Otherwise write "No stack change". -->

## Checklist

- [ ] Branch is up to date with `main` (`git merge origin/main`; never rebase)
- [ ] Line added to `docs/plans/Updates-Completed.md`, and `STATUS.md` updated if Now, checks or decisions changed (AGENTS.md section 5)
- [ ] Every commit signed off (`Signed-off-by: Name <email>`; agents also add `Requested-by:`)
- [ ] Nothing tied to one computer: no absolute paths, keys, `.env`, local data or editor settings
- [ ] Works on Windows (launcher and commands in docs)
- [ ] No safety rule is weakened (AGENTS.md section 8)
- [ ] Owner asked first, if this is a security concern or deletes real files or unmerged work for good (AGENTS.md section 3)
- [ ] Checks run (AGENTS.md section 7) and their results below

## Checks run

<!-- Paste the short results, for example "ruff clean, 360 passed / 29 skipped, frontend 27 passed". A change to Markdown files only needs the rule check. -->
