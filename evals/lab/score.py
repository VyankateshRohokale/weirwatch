"""Scores an approach: uv run python -m lab.score --approach rules (in evals/).

Every answer is saved, so the tables can be made again without asking a model.
"""

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from lab.check import EVALS, Case, load_cases
from lab.plan import SETUPS
from weirwatch import rules
from weirwatch.diagnosis import Diagnosis, invalid_evidence
from weirwatch.incident import Incident

APPROACHES: dict[str, Callable[[Incident], Diagnosis]] = {"rules": rules.diagnose}
FAULTS = [fault for fault in SETUPS if fault != "healthy"]


def run(case: Case, approach: Callable[[Incident], Diagnosis], number: int) -> dict[str, Any]:
    """Ask for a diagnosis. Only the incident is passed on, never the label."""
    begin = time.perf_counter()
    answer = approach(case.incident)
    took = time.perf_counter() - begin
    fault = case.label["fault"]
    return {
        "id": case.incident.id,
        "run": number,
        "expected": "no_incident" if fault == "healthy" else fault,
        "expected_server": case.label["affected_server"],
        "answer": answer.model_dump(),
        "invalid_evidence": invalid_evidence(answer, case.incident),
        "seconds": round(took, 4),
        "tokens": 0,
    }


def share(part: int, whole: int) -> str:
    """Always show the counts, because a percentage hides how few there are."""
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "0/0"


def report(rows: list[dict[str, Any]]) -> str:
    given = Counter(row["answer"]["cause"] for row in rows)
    expected = Counter(row["expected"] for row in rows)
    right = Counter(row["expected"] for row in rows if row["answer"]["cause"] == row["expected"])
    complete = sum(
        row["answer"]["cause"] == row["expected"]
        and row["answer"]["affected_server"] == row["expected_server"]
        for row in rows
    )
    healthy = [row for row in rows if row["expected"] == "no_incident"]
    alarms = sum(row["answer"]["cause"] in FAULTS for row in healthy)
    evidence = sum(len(row["answer"]["evidence"]) for row in rows)
    invalid = sum(len(row["invalid_evidence"]) for row in rows)
    seconds = [row["seconds"] for row in rows]
    lines = [
        "| Measure | Result |",
        "|---|---:|",
        f"| Correct cause | {share(right.total(), len(rows))} |",
        f"| Correct cause and server | {share(complete, len(rows))} |",
        f"| False alarms in healthy periods | {share(alarms, len(healthy))} |",
        f'| Answers "unknown" | {share(given["unknown"], len(rows))} |',
        f"| Invalid evidence | {share(invalid, evidence)} |",
        f"| Seconds per incident, median (highest) | {statistics.median(seconds):.3f} "
        f"({max(seconds):.3f}) |",
        f"| Tokens per incident, mean | {statistics.mean(row['tokens'] for row in rows):.0f} |",
        "",
        "| Cause | Found (recall) | Right when given (precision) |",
        "|---|---:|---:|",
    ]
    for cause in [*FAULTS, "no_incident"]:
        lines.append(
            f"| `{cause}` | {share(right[cause], expected[cause])} "
            f"| {share(right[cause], given[cause])} |"
        )
    wrong = [row for row in rows if row["answer"]["cause"] != row["expected"]]
    lines += ["", "Wrong answers:" if wrong else "No wrong answers."]
    lines += [
        f"- `{row['id']}`: `{row['answer']['cause']}` instead of `{row['expected']}`"
        for row in wrong
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--approach", choices=APPROACHES, required=True)
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--final", action="store_true", help="needed for the test set")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        parser.error("the test set is for one final run after all tuning; add --final to do it")

    cases = [case for case in load_cases() if case.split == args.split]
    rows = [run(case, APPROACHES[args.approach], number=1) for case in cases]
    folder = EVALS / "results"
    folder.mkdir(exist_ok=True)
    name = f"{args.approach}-{args.split}"
    (folder / f"{name}.json").write_text(json.dumps(rows, indent=1) + "\n")
    title = f"# {args.approach}, {args.split} set, {len(cases)} incidents\n\n"
    (folder / f"{name}.md").write_text(title + report(rows))
    print(title + report(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
