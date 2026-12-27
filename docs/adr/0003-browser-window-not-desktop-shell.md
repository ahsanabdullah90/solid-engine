---
status: accepted
date: 2026-12-11
---

# Show the app in a browser window, not a desktop shell

## Context and problem

The screens are a web app served on `localhost`. They still need to open like a desktop program.

## Options considered

- An Edge or Chrome window in `--app` mode, opened by the launcher
- A desktop shell (Electron or Tauri)

## Decision

Chosen: the `--app` window.
Recorded reasons: a desktop shell is heavy extra infrastructure for an app that runs on one computer, and Tauri would need a Rust toolchain.

## Consequences

- Good: no extra build tools or packaged browser engine to maintain.
- Bad: the window depends on the browser installed on the computer. Without Edge or Chrome, the Windows launcher opens a normal browser tab.

## Confirmation

[`docs/ENGINEERING.md`](../ENGINEERING.md) forbids wrapping the screens in Electron or Tauri; reviewers check it.

## More information

`start.ps1`, `start.sh`.
