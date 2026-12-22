"""Freezes everything that decides an answer, in evals/: uv run python -m lab.frozen --write

The final test refuses to run if anything changed since. Without --write it only compares.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from lab.check import EVALS

FILE = EVALS / "frozen.json"
CODE = ["src/weirwatch/*.py", "evals/repeats.json"]
CODE += [f"evals/lab/{name}.py" for name in ("final", "repeats", "saved", "score")]
UNUSED = {"__init__.py", "cli.py", "page.py", "report.py", "recorder.py"}  # change no answer


def current(root: Path = EVALS.parent) -> dict[str, str]:
    """Return a checksum for each file of code and one for each set of data."""
    code = sorted(path for pattern in CODE for path in root.glob(pattern))
    found = {
        path.relative_to(root).as_posix(): _checksum([path])
        for path in [*code, root / "uv.lock"]
        if path.name not in UNUSED
    }
    for name in ("incidents", "labels"):
        folder = root / "evals" / name / "test"
        found[f"evals/{name}/test"] = _checksum(sorted(folder.iterdir()))
    return found


def _checksum(paths: list[Path]) -> str:
    total = hashlib.sha256()
    for path in paths:
        # The same on Windows, where Git may write other line endings.
        data = path.read_bytes()
        total.update(data if path.suffix == ".gz" else data.replace(b"\r\n", b"\n"))
    return total.hexdigest()


def changed() -> list[str]:
    """Return what differs from the frozen state."""
    if not FILE.exists():
        return ["nothing is frozen yet"]
    frozen, now = json.loads(FILE.read_text()), current()
    return sorted(name for name in frozen | now if frozen.get(name) != now.get(name))


def digest() -> str:
    return hashlib.sha256(json.dumps(current(), sort_keys=True).encode()).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="freeze the current state")
    if parser.parse_args().write:
        FILE.write_text(json.dumps(current(), indent=2) + "\n", newline="\n")
    found = changed()
    print(f"frozen as {digest()}" if not found else f"changed since the freeze: {found}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
