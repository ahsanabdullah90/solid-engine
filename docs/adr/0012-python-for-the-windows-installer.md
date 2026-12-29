---
status: accepted
date: 2026-12-29
---

# The installer carries its own Python: python-build-standalone

## Context and problem

The Windows installer must work on a PC with no Python, Node, Git or internet to install or start
the app. The add-on Install buttons still need to make environments of their own and install into
them.

## Options considered

- python-build-standalone, the `install_only` archive
- python.org's Windows embeddable zip
- Freezing the app into one program with a freezer such as PyInstaller

## Decision

Chosen: python-build-standalone, pinned by release and SHA-256, because it is a full Python that
is only unpacked into the program folder. The embeddable zip comes without `venv` and `ensurepip`,
which add-ons need. A frozen program cannot install add-ons into itself.

## Consequences

- Good: the same Python on every PC; nothing to install first; add-ons work as they do today.
- Bad: a new Python version is a change here, reviewed like any other, and the installer grows by
  the size of Python.

## Confirmation

`.github/scripts/build_windows.py` checks the SHA-256 and fails unless an environment with pip can
be made from the unpacked Python.

## More information

[python-build-standalone](https://github.com/astral-sh/python-build-standalone).
