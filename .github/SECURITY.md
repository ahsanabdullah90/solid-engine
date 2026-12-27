# Security

## Reporting a problem

This repository is public, so please do not put the details of a vulnerability in an issue or a
pull request. Open an issue that only says you have a security report and asks for a private way to
send it; the owner will answer there.

Only the latest `main` gets fixes.

## What the app promises

The guarantees about files and privacy are in [AGENTS.md](../AGENTS.md), section 8, and the threat
model is in [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md). A way around any of them is a
security problem.

## What is checked every day

The full CI run scans the whole history for secrets, checks the locked Python and npm packages for
known vulnerabilities and checks their licences. A finding that has to wait is listed with its
reason and end date in [security-exceptions.json](security-exceptions.json).
