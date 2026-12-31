"""`python -m tools.made_up_library FOLDER --files 150 --seed 1`"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tools.made_up_library import Refused, build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.made_up_library")
    parser.add_argument("folder", type=Path, help="a new or empty folder outside this project")
    parser.add_argument("--files", type=int, default=150)
    parser.add_argument("--seed", type=int, default=1)
    given = parser.parse_args(argv)
    try:
        listing = build(given.folder, given.files, given.seed)
    except (Refused, OSError) as error:
        print(f"ERROR: {error}")
        return 1
    print(f"Made {given.files} files. The list of what is true is {listing}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
