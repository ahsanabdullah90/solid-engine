---
status: accepted
date: 2026-12-27
---

# Move to Tailwind CSS 4 and keep the Tailwind 3 look

## Context and problem

The expansion plan asks for current versions of the screen libraries, with no change in how the app looks or behaves. Tailwind CSS 4 changes several defaults (colours, border, placeholder, button cursor, hover on touch screens, spacing between children, line heights) and sets higher browser versions. It also adds vendor prefixes itself.

## Options considered

- Stay on Tailwind CSS 3.4
- Tailwind CSS 4 with its new defaults
- Tailwind CSS 4 with a compatibility block that keeps the old defaults

## Decision

Chosen: Tailwind CSS 4 with the compatibility block in `frontend/src/index.css`, through its PostCSS plugin. `autoprefixer` is removed.

## Consequences

- Good: current version, and the screens look and behave as before.
- Bad: the app needs Edge or Chrome 111, Firefox 128 or Safari 16.4 or newer.
- Bad: the colours and `space-y-*` differ from Tailwind's own documentation until the block is removed.
- The app's own CSS rules live in `@layer utilities`, so that `hover:` and `focus:` classes still win over them.
- Left as Tailwind 4 has it: the line in a `divide-y` list is now drawn under a row instead of above the next one, in the same place on screen.

## Confirmation

Before and after screenshots of every screen, taken for the upgrade. A later change to the compatibility block needs the same comparison.

## More information

[Tailwind CSS upgrade guide](https://tailwindcss.com/docs/upgrade-guide), `frontend/src/index.css`, [`docs/SETUP.md`](../SETUP.md).
