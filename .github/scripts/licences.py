"""Check that every locked package has a licence the app can ship with.

    python .github/scripts/licences.py    after `npm ci` and installing the backend with its add-ons

The rule is in docs/ENGINEERING.md (Licences). Permissive licences and MPL pass; a few packages
have an exception of their own. Anything else, such as GPL, AGPL, LGPL or a licence that cannot
be told, fails until someone has looked at it. Only the package's own licence is read: a wheel can
carry compiled parts under other terms. Locked packages that are not installed here are listed
as not checked.
"""

from __future__ import annotations

import json
import re
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# BlueOak-1.0.0 is permissive: it asks only that its text or a link to it goes with each copy.
ALLOWED = re.compile(
    r"(?i)^(MIT(-0|-CMU| License)?|ISC|0BSD|Zlib|CC0-1\.0|PSF-2\.0|Python-2\.0|PostgreSQL|BlueOak-1\.0\.0"
    r"|(2-clause |3-clause )?BSD([- ][23]-Clause| License| 2-Clause License)?"
    r"|Apache([- ]2\.0|-2\.0| Software License| License,? (Version )?2\.0)"
    r"|MPL-2\.0|Mozilla Public License 2\.0 \(MPL 2\.0\))$"
)
# Exceptions hold for these packages and these licences only.
EXCEPTIONS = {
    "psycopg": "LGPL-3.0-only",  # installed unchanged, as a separate library
    "psycopg-binary": "LGPL-3.0-only",
    "psycopg-pool": "LGPL-3.0-only",
    "caniuse-lite": "CC-BY-4.0",  # browser data used while building the screens
    # Its wrapper is BSD-3-Clause or Apache-2.0; the libraries built into PDFium are all
    # permissive (checked against the licence files in the wheel, version 5.16.1).
    "pypdfium2": "BSD-3-Clause, Apache-2.0, dependency licenses",
    # Fonts under the SIL Open Font License; its text goes into the build beside them.
    "@fontsource/inter": "OFL-1.1",
    "@fontsource/jetbrains-mono": "OFL-1.1",
    "@fontsource/plus-jakarta-sans": "OFL-1.1",
}
# Packages whose metadata names no licence; checked by hand against the licence file they ship.
CHECKED_BY_HAND = {"pgserver": "Apache-2.0"}
OURS = {"solid-engine-backend", "solid-engine-ui"}
# Every folder with an npm lock file.
NPM_FOLDERS = ("frontend", "tools/api-types")


def allowed(expression: str) -> bool:
    """An SPDX-like expression: `OR` needs one allowed side, `AND` needs all of them."""
    text = expression.strip()
    if ALLOWED.match(text):  # also the names that contain brackets
        return True
    if "(" in text:
        inner = re.search(r"\(([^()]*)\)", text)
        if inner is None:
            return False
        verdict = "MIT" if allowed(inner[1]) else "refused"
        return allowed(text[: inner.start()] + verdict + text[inner.end() :])
    return any(
        all(ALLOWED.match(part.strip()) for part in re.split(r"\s+AND\s+", choice))
        for choice in re.split(r"\s+OR\s+", text.strip())
    )


def python_licence(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    classifiers = [
        value.split("::")[-1].strip()
        for value in meta.get_all("Classifier") or []
        if value.startswith("License ::") and value.strip() != "License :: OSI Approved"
    ]
    if classifiers:
        return " AND ".join(classifiers)
    text = (meta.get("License") or "").strip()
    return text.splitlines()[0] if text else "unknown"


def passes(name: str, licence: str) -> bool:
    return allowed(licence) or EXCEPTIONS.get(name) == licence


def locked_names() -> set[str]:
    lines = (REPO_ROOT / "backend" / "constraints.txt").read_text(encoding="utf-8").splitlines()
    return {
        re.sub(r"[-_.]+", "-", line.split("==")[0]).lower()
        for line in lines
        if "==" in line and not line.startswith("#")
    }


def python_check() -> tuple[list[str], list[str]]:
    """(packages with a licence to look at, locked packages that are not installed here)."""
    problems, seen = [], set()
    wanted = locked_names() - OURS
    for dist in metadata.distributions():
        name = re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()
        if name not in wanted:
            continue
        seen.add(name)
        licence = CHECKED_BY_HAND.get(name) or python_licence(dist)
        if not passes(name, licence):
            problems.append(f"Python {name}: {licence}")
    return sorted(problems), sorted(wanted - seen)


def npm_problems() -> list[str]:
    problems = set()
    for folder in NPM_FOLDERS:
        lock = json.loads((REPO_ROOT / folder / "package-lock.json").read_text(encoding="utf-8"))
        for path, info in lock["packages"].items():
            name = path.rsplit("node_modules/", 1)[-1]
            licence = str(info.get("license") or "unknown")
            if path and not passes(name, licence):
                problems.add(f"npm {name}: {licence}")
    return sorted(problems)


def main() -> int:
    python_problems, missing = python_check()
    problems = python_problems + npm_problems()
    for name in missing:
        print(f"NOT CHECKED  Python {name}: not installed on this computer")
    for line in problems:
        print(f"FAIL  {line}")
    print(f"{len(problems)} licences to look at, {len(missing)} packages not checked.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
