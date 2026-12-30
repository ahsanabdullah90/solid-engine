"""Score the search on a list of questions with known right files. Nothing leaves this computer.

python scripts/score_search.py               read .local/search-questions.json
python scripts/score_search.py --questions F another question file
python scripts/score_search.py --show-text   also print the missed questions and file names

The question file is a list; each entry names every file that would be a right answer, by its
name or the end of its path. An empty list means "your files do not say".

    [{"question": "When does the car insurance end?", "files": ["Car/insurance.pdf"]},
     {"question": "What is my blood group?", "files": []}]

Word search only, as the Search screen does it without a search model. The question file holds
private things: keep it in .local/, which Git ignores. Without --show-text only counts and
question numbers are printed, never a question, a file name or a passage.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.engine import make_url  # noqa: E402

from app.config import REPO_ROOT, settings  # noqa: E402

QUESTION_FILE = REPO_ROOT / ".local" / "search-questions.json"
TOP = 5
KINDS = ("words only", "with a number", "not in Latin letters")
SEARCH_LIMIT = 25  # what the Search screen asks for
CLOUD_CLIENTS = {"anthropic": ("Anthropic", "AsyncAnthropic"), "openai": ("OpenAI", "AsyncOpenAI")}
CLOUD_KEY_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
)
THIS_COMPUTER = {None, "", "localhost", "127.0.0.1", "::1"}

Search = Callable[[str], Awaitable[list[str]]]  # question -> full paths, best first


class Refused(Exception):
    """The script will not run. The message never holds anything from the question file."""


@dataclass(frozen=True)
class Question:
    text: str
    files: tuple[str, ...]


@dataclass
class Score:
    total: int = 0
    answerable: int = 0
    positions: dict[int, int | None] = field(default_factory=dict)  # question number -> position
    not_indexed: list[int] = field(default_factory=list)
    results: dict[int, list[str]] = field(default_factory=dict)

    @property
    def missed(self) -> list[int]:
        return [n for n, place in self.positions.items() if place is None or place > TOP]

    @property
    def hits(self) -> int:
        return self.answerable - len(self.missed)

    @property
    def mean_reciprocal_rank(self) -> float:
        if not self.answerable:
            return 0.0
        return sum(1 / place for place in self.positions.values() if place) / self.answerable

    @property
    def mean_position(self) -> float | None:
        found = [place for place in self.positions.values() if place]
        return sum(found) / len(found) if found else None


# --------------------------------------------------------------------------- nothing may leave
def _refuse_client(self: Any, *args: Any, **kwargs: Any) -> None:
    raise Refused("A cloud AI client is not allowed while search is being scored.")


def block_cloud() -> None:
    """Take the cloud keys and clients away from this process, before any search code runs."""
    settings.anthropic_api_key = None
    settings.deepseek_api_key = None
    for name in CLOUD_KEY_VARIABLES:
        os.environ.pop(name, None)
    for module_name, class_names in CLOUD_CLIENTS.items():
        module = __import__(module_name)
        for class_name in class_names:
            setattr(getattr(module, class_name), "__init__", _refuse_client)  # noqa: B010


def require_no_cloud() -> None:
    """Refuse to go on if a question could still reach a cloud AI or another computer."""
    if settings.anthropic_api_key or settings.deepseek_api_key:
        raise Refused("A cloud AI key is still set.")
    for module_name, class_names in CLOUD_CLIENTS.items():
        module = __import__(module_name)
        for class_name in class_names:
            try:
                getattr(module, class_name)(api_key="not-a-key")
            except Refused:
                continue
            raise Refused("A cloud AI client can still be made.")
    if make_url(settings.database_url).host not in THIS_COMPUTER:
        raise Refused("The database is on another computer, so the questions would leave this one.")


# --------------------------------------------------------------------------- reading and scoring
def load_questions(path: Path) -> list[Question]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # Notepad may add a BOM
    except FileNotFoundError as exc:
        raise Refused(f"There is no question file at {path}.") from exc
    except json.JSONDecodeError as exc:
        raise Refused(f"The question file is not valid JSON (line {exc.lineno}).") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"The question file could not be read ({type(exc).__name__}).") from None
    if not isinstance(data, list) or not data:
        raise Refused("The question file must be a list of questions.")
    questions = []
    for number, entry in enumerate(data, start=1):
        text = entry.get("question") if isinstance(entry, dict) else None
        files = entry.get("files") if isinstance(entry, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise Refused(f"Question {number} has no text.")
        if not isinstance(files, list) or not all(isinstance(f, str) and f.strip() for f in files):
            raise Refused(f"Question {number}: 'files' must be a list of file names.")
        questions.append(Question(text=text, files=tuple(files)))
    return questions


def is_file(full_path: str, expected: str) -> bool:
    """True when ``expected`` (a name, or the end of a path) names this file."""
    path = full_path.replace("\\", "/").casefold()
    want = expected.replace("\\", "/").strip("/").casefold()
    return path == want or path.endswith(f"/{want}")


def kind_of(text: str) -> str:
    """Which kind of question this is, for the score by kind."""
    if any(char.isdigit() for char in text):
        return "with a number"
    if any(char.isalpha() and not unicodedata.name(char, "").startswith("LATIN") for char in text):
        return "not in Latin letters"
    return "words only"


async def score(questions: list[Question], search: Search, indexed: list[str]) -> Score:
    result = Score(total=len(questions))
    for number, question in enumerate(questions, start=1):
        if not question.files:
            continue
        result.answerable += 1
        if not any(is_file(path, want) for path in indexed for want in question.files):
            result.not_indexed.append(number)
        found = await search(question.text)
        result.results[number] = found[:TOP]
        result.positions[number] = next(
            (
                place
                for place, path in enumerate(found, start=1)
                if any(is_file(path, want) for want in question.files)
            ),
            None,
        )
    return result


def report(result: Score, questions: list[Question], *, show_text: bool) -> str:
    def numbers(values: list[int]) -> str:
        return ", ".join(map(str, values)) or "none"

    percent = 100 * result.hits / result.answerable if result.answerable else 0.0
    position = result.mean_position
    by_kind: dict[str, list[int]] = {}
    for number, place in result.positions.items():
        counts = by_kind.setdefault(kind_of(questions[number - 1].text), [0, 0])
        counts[1] += 1
        if place is not None and place <= TOP:
            counts[0] += 1
    kind_line = ", ".join(
        f"{kind} {by_kind[kind][0]} of {by_kind[kind][1]}" for kind in KINDS if kind in by_kind
    )
    lines = [
        f"Questions: {result.total} ({result.answerable} with a right file, "
        f"{result.total - result.answerable} without)",
        f"Right file in the top {TOP}: {result.hits} of {result.answerable} ({percent:.1f}%)",
        f"Score for position (1 is best): {result.mean_reciprocal_rank:.3f}",
        "Average position of the right file, when found: "
        + (f"{position:.1f}" if position else "none found"),
        f"Missed (question numbers): {numbers(result.missed)}",
        f"Right file not tracked by the app: {numbers(result.not_indexed)}",
    ]
    if kind_line:
        lines.insert(2, f"By kind: {kind_line}")
    if show_text:
        for number in result.missed:
            question = questions[number - 1]
            lines += ["", f"{number}. {question.text}", f"   right: {', '.join(question.files)}"]
            lines += [f"   found: {path}" for path in result.results[number]] or ["   found: -"]
    return "\n".join(lines)


# --------------------------------------------------------------------------- the real search
async def score_app_search(questions: list[Question]) -> Score:
    """Score word search over the files the app tracks. Reads only."""
    from sqlalchemy import select

    from app.db.models import Asset, AssetStatus
    from app.db.session import AsyncSessionLocal
    from app.services.passage_search import find_files

    async with AsyncSessionLocal() as db:
        indexed = list(
            await db.scalars(select(Asset.full_path).where(Asset.status != AssetStatus.QUARANTINED))
        )

        async def search(text: str) -> list[str]:
            hits = await find_files(db, text, limit=SEARCH_LIMIT)
            return [hit.asset.full_path for hit in hits]

        return await score(questions, search, indexed)


async def _score_and_close(questions: list[Question]) -> Score:
    from app.db.session import engine

    try:
        return await score_app_search(questions)
    finally:
        await engine.dispose()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Score search on questions with known files.")
    parser.add_argument("--questions", type=Path, default=QUESTION_FILE)
    parser.add_argument("--show-text", action="store_true", help="print questions and file names")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # a Windows console may not hold every letter
    try:
        block_cloud()
        require_no_cloud()
        questions = load_questions(args.questions)
        result = asyncio.run(_score_and_close(questions))
    except Refused as exc:
        print(f"Refused: {exc}")
        return 2
    except Exception as exc:
        # A database error repeats the words searched for, so only its kind is printed.
        print(f"Search failed ({type(exc).__name__}). Is Solid Engine running?")
        return 1
    print(report(result, questions, show_text=args.show_text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
