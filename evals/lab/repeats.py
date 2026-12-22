"""Draws the test incidents that are asked again, in evals/: uv run python -m lab.repeats

Only the IDs are used, no label and no content. The list is saved before the test starts.
"""

import json
import random
import sys
from pathlib import Path

from lab.check import EVALS
from weirwatch.incident import SUFFIX

FILE = EVALS / "repeats.json"
SEED = 2026
COUNT = 5
AGAIN = 2  # times, after the main run


def draw(folder: Path = EVALS / "incidents" / "test") -> list[str]:
    ids = sorted(path.name.removesuffix(SUFFIX) for path in folder.glob(f"*{SUFFIX}"))
    return sorted(random.Random(SEED).sample(ids, COUNT))


def saved() -> list[str]:
    ids: list[str] = json.loads(FILE.read_text())["incidents"]
    return ids


def main() -> int:
    text = json.dumps({"seed": SEED, "incidents": draw()}, indent=2) + "\n"
    FILE.write_text(text, newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
