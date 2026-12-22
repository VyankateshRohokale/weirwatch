"""Scores an approach, in evals/:

uv run python -m lab.score --approach rules
uv run python -m lab.score --approach single --estimate
uv run python -m lab.score --approach single --runs 3 --max-tokens 150000

Every answer is saved at once. A run that stops at a limit goes on where it stopped when
the same command is started again.
"""

import argparse
import json
import os
import statistics
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lab.check import EVALS, Case, load_cases
from lab.plan import SETUPS
from weirwatch import answer, investigator, llm, single
from weirwatch.incident import Incident

FAULTS = [fault for fault in SETUPS if fault != "healthy"]
Approach = Callable[[Incident], answer.Result]
Row = dict[str, Any]
MODEL_APPROACHES = {"single": single.diagnose, "investigator": investigator.diagnose}


def run(case: Case, approach: Approach, number: int) -> Row:
    """Ask for a diagnosis. Only the incident is passed on, never the label."""
    result = approach(case.incident)
    fault = case.label["fault"]
    return {
        "id": case.incident.id,
        "run": number,
        "expected": "no_incident" if fault == "healthy" else fault,
        "expected_server": case.label["affected_server"],
        **result.model_dump(),
    }


def version(approach: str) -> str:
    if approach == "single":
        return answer.version(single.INSTRUCTIONS, [answer.submit_tool()])
    return answer.version(investigator.INSTRUCTIONS, investigator.tools())


def worst_case(approach: str, case: Case) -> int:
    """Return the most tokens that one incident can use."""
    if approach == "investigator":
        return investigator.MAX_TOKENS
    tool = llm.estimate_tokens(json.dumps(answer.submit_tool()))
    asked = llm.estimate_tokens(json.dumps(single.questions(case.incident))) + tool
    # A correction repeats the question and adds the rejected answer.
    return 2 * asked + 3 * llm.MAX_ANSWER_TOKENS


def collect(
    cases: list[Case], approach: Approach, runs: int, path: Path, about: Row, max_tokens: int
) -> tuple[list[Row], str | None]:
    """Fill the file with the missing answers. Return all, and why it stopped early."""
    rows: list[Row] = []
    if path.exists():
        saved = [json.loads(line) for line in path.read_text().splitlines()]
        if saved[0] != about:
            raise SystemExit(f"{path.name} has answers to another question or model: {saved[0]}")
        rows = saved[1:]
    else:
        path.write_text(json.dumps(about) + "\n")
    done = {(row["id"], row["run"]) for row in rows}
    used = 0
    with path.open("a") as f:
        for number in range(1, runs + 1):
            for case in cases:
                if (case.incident.id, number) in done:
                    continue
                if about["model"] and used + worst_case(about["approach"], case) > max_tokens:
                    return rows, "the next incident could go over --max-tokens"
                row = run(case, approach, number)
                used += row["prompt_tokens"] + row["answer_tokens"]
                if row["blocked"]:  # not an answer, so it is not saved and will be asked again
                    return rows, row["failure"]
                f.write(json.dumps(row) + "\n")
                f.flush()
                rows.append(row)
    return rows, None


def share(part: int, whole: int) -> str:
    """Always show the counts, because a percentage hides how few there are."""
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "0/0"


def given_cause(row: Row) -> str:
    """The rules stand in for a model that failed. That is no success of the model."""
    return "failed" if row["source"] == "fallback" else str(row["diagnosis"]["cause"])


def report(rows: list[Row]) -> str:
    given = Counter(given_cause(row) for row in rows)
    expected = Counter(row["expected"] for row in rows)
    right = Counter(row["expected"] for row in rows if given_cause(row) == row["expected"])
    complete = sum(
        given_cause(row) == row["expected"]
        and row["diagnosis"]["affected_server"] == row["expected_server"]
        for row in rows
    )
    healthy = [row for row in rows if row["expected"] == "no_incident"]
    alarms = sum(given_cause(row) in FAULTS for row in healthy)
    evidence = sum(len(row["diagnosis"]["evidence"]) for row in rows if row["source"] != "fallback")
    invalid = sum(len(row["invalid_evidence"]) for row in rows if row["source"] != "fallback")
    tokens = [row["prompt_tokens"] + row["answer_tokens"] for row in rows]
    seconds = [row["seconds"] for row in rows]
    lines = [
        "| Measure | Result |",
        "|---|---:|",
        f"| Correct cause | {share(right.total(), len(rows))} |",
        f"| Correct cause and server | {share(complete, len(rows))} |",
        f"| False alarms in healthy periods | {share(alarms, len(healthy))} |",
        f'| Answers "unknown" | {share(given["unknown"], len(rows))} |',
        f"| No usable answer from the model | {share(given['failed'], len(rows))} |",
        f"| Answers sent back once | {share(sum(bool(r['rejected']) for r in rows), len(rows))} |",
        f"| Invalid evidence | {share(invalid, evidence)} |",
        f"| Seconds per incident, median (highest) | {statistics.median(seconds):.3f} "
        f"({max(seconds):.3f}) |",
        f"| Tokens per incident, mean | {statistics.mean(tokens):.0f} |",
        "",
        "| Cause | Found (recall) | Right when given (precision) |",
        "|---|---:|---:|",
    ]
    for cause in [*FAULTS, "no_incident"]:
        lines.append(
            f"| `{cause}` | {share(right[cause], expected[cause])} "
            f"| {share(right[cause], given[cause])} |"
        )
    wrong = [row for row in rows if given_cause(row) != row["expected"]]
    lines += ["", "Wrong answers:" if wrong else "No wrong answers."]
    lines += [
        f"- `{row['id']}`, run {row['run']}: `{given_cause(row)}` instead of `{row['expected']}`"
        for row in wrong
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--approach", choices=["rules", *MODEL_APPROACHES], required=True)
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--final", action="store_true", help="needed for the test set")
    parser.add_argument("--runs", type=int, default=1, help="how often to ask about each incident")
    parser.add_argument("--model", default=llm.DEFAULT_MODEL)
    parser.add_argument("--estimate", action="store_true", help="show the tokens and stop")
    parser.add_argument("--max-tokens", type=int, default=0, help="stop before using more")
    parser.add_argument("--name", help="name of the result files")
    args = parser.parse_args()
    cases = [case for case in load_cases() if case.split == args.split]
    about: Row = {"approach": args.approach, "split": args.split, "model": None, "version": None}
    if args.approach in MODEL_APPROACHES:
        about |= {"model": args.model, "version": version(args.approach)}
        worst = args.runs * sum(worst_case(args.approach, case) for case in cases)
        print(
            f"{len(cases)} incidents x {args.runs}: {worst:,} tokens if every answer is as "
            "long as allowed and needs a correction",
            file=sys.stderr,
        )
    if args.estimate:
        return 0
    if args.split == "test" and not args.final:
        parser.error("the test set is for one final run after all tuning; add --final to do it")

    path = EVALS / "results" / f"{args.name or f'{args.approach}-{args.split}'}.jsonl"
    path.parent.mkdir(exist_ok=True)
    if args.approach == "rules":
        approach: Approach = answer.by_rules
        path.unlink(missing_ok=True)  # free, and the same every time
    else:
        if args.max_tokens <= 0:
            parser.error("--max-tokens is needed, so that a run cannot use up the daily limit")
        model = llm.Groq(os.environ.get(llm.KEY_VARIABLE, ""), args.model)

        def approach(incident: Incident) -> answer.Result:
            return MODEL_APPROACHES[args.approach](incident, model)

    rows, stopped = collect(cases, approach, args.runs, path, about, args.max_tokens)
    if stopped:
        print(f"stopped after {len(rows)} answers: {stopped}", file=sys.stderr)
        return 1
    title = f"# {args.approach}, {args.split} set, {len(cases)} incidents, {args.runs} run(s)\n\n"
    path.with_suffix(".md").write_text(title + report(rows))
    print(title + report(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
