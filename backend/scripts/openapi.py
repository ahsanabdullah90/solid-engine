"""Save the API's description (OpenAPI), so that every change to the API shows in a diff.

python scripts/openapi.py          after changing a route or what it takes or returns
python scripts/openapi.py --check  fail if openapi.json is not what the app produces (CI)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
SAVED = BACKEND_DIR / "openapi.json"


def current() -> str:
    sys.path.insert(0, str(BACKEND_DIR))
    from app.main import app

    described = app.openapi()
    # Raised by every release, and no part of what the screens rely on.
    described = {**described, "info": {**described["info"], "version": "2"}}
    return json.dumps(described, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    text = current()
    if "--check" in argv:
        if SAVED.read_text(encoding="utf-8") != text:
            print("openapi.json does not match the app. Run: python scripts/openapi.py")
            return 1
        print("openapi.json is up to date.")
        return 0
    SAVED.write_text(text, encoding="utf-8", newline="\n")
    print("Wrote openapi.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
