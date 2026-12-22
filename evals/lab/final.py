"""The one final test on the test set, in evals/:

uv run python -m lab.final --estimate --tokens-per-day 200000 --requests-per-day 100
uv run python -m lab.final --dry-run --tokens-per-day 200000 --requests-per-day 100
uv run python -m lab.final --tokens-per-day 200000 --requests-per-day 100

The last one asks a real model. It stops before a daily limit. Start the same command again on
the next day and it goes on where it stopped. The other two never use the network or a key.
"""

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from lab import frozen
from lab.check import EVALS, Case, load_cases
from lab.saved import CALLS, DAY, Budget, SavedModel, read
from lab.score import MODEL_APPROACHES, Row, collect, measures, report, version, worst_case
from weirwatch import answer, investigator, llm
from weirwatch.incident import Incident

FOLDER = EVALS / "results" / "final"
MODEL = llm.DEFAULT_MODEL
RUNS = 3
NAMES = ["rules", *MODEL_APPROACHES]


def _ask(
    folder: Path,
    name: str,
    approach: str,
    cases: list[Case],
    number: int,
    about: Row,
    model: llm.Model,
    budget: Budget,
) -> tuple[list[Row], str | None]:
    saved = SavedModel(folder / f"{name}{CALLS}", model, budget)

    def ask(incident: Incident) -> answer.Result:
        saved.start(incident.id, number)
        return MODEL_APPROACHES[approach](incident, saved)

    return collect(cases, ask, number, folder / f"{name}.jsonl", about, 0)


def go(
    folder: Path,
    cases: list[Case],
    trial: Case | None,
    runs: int,
    model: llm.Model,
    budget: Budget,
    freeze: str,
) -> str | None:
    """Do what is missing. Return why it stopped, or None if everything is finished."""
    folder.mkdir(parents=True, exist_ok=True)
    about: Row = {"split": cases[0].split, "model": None, "version": None, "frozen": freeze}
    rules_about = {"approach": "rules", **about}
    collect(cases, answer.by_rules, 1, folder / "rules.jsonl", rules_about, 0)
    texts = {
        name: {"approach": name, **about, "model": MODEL, "version": version(name)}
        for name in MODEL_APPROACHES
    }
    if trial:
        # One development incident first: a technical mistake must not use up the test set.
        for name in MODEL_APPROACHES:
            text = texts[name] | {"split": "trial"}
            rows, stopped = _ask(folder, f"trial-{name}", name, [trial], 1, text, model, budget)
            if stopped:
                return stopped
            if rows[0]["source"] != "llm":
                return f"no usable answer in the technical trial of {name}: {rows[0]['failure']}"
    for number in range(1, runs + 1):  # run by run, so that all approaches are compared early
        for name in MODEL_APPROACHES:
            _, stopped = _ask(folder, name, name, cases, number, texts[name], model, budget)
            if stopped:
                return stopped
    return None


def write_reports(folder: Path) -> str:
    """Write one report per approach and a comparison of all."""
    results = {name: read(folder / f"{name}.jsonl")[1:] for name in NAMES}
    for name, rows in results.items():
        (folder / f"{name}.md").write_text(f"# {name}, test set\n\n{report(rows)}")
    columns = {name: measures(rows) for name, rows in results.items()}
    lines = ["# Final test", "", f"| Measure | {' | '.join(NAMES)} |", "|---|---:|---:|---:|"]
    for measure in columns[NAMES[-1]]:
        cells = [columns[name].get(measure, "one run") for name in NAMES]
        lines.append(f"| {measure} | {' | '.join(cells)} |")
    calls = [row for name in MODEL_APPROACHES for row in read(folder / f"{name}{CALLS}")]
    interrupted = sum("interrupted" in row for row in calls)
    lines += ["", f"Calls repeated after a lost connection or an error at Groq: {interrupted}."]
    text = "\n".join(lines) + "\n"
    (folder / "final.md").write_text(text)
    return text


class FakeModel:
    """Looks four times and then finds nothing. It knows no answers and uses no network."""

    LOOKS: tuple[tuple[str, dict[str, Any]], ...] = (
        ("list_servers", {"to_second": 10}),
        ("list_servers", {"from_second": 30}),
        ("scaling_events", {}),
        ("search_logs", {"event": "health_changed"}),
    )
    ANSWER_TOKENS = 400

    def __init__(self) -> None:
        self.asked = 0

    def ask(self, messages: list[llm.Message], tools: list[llm.Tool], force: str | None) -> Any:
        self.asked += 1
        looks = sum(message["role"] == "tool" for message in messages)
        if force is None and looks < len(self.LOOKS):
            tool, arguments = self.LOOKS[looks]
        else:
            tool = answer.SUBMIT
            arguments = {"cause": "unknown", "affected_server": None, "confidence": "low"}
            arguments |= {"evidence": [], "explanation": "Fake.", "suggested_fix": "None."}
        return llm.Reply(
            tool=tool,
            arguments=json.dumps(arguments),
            prompt_tokens=llm.estimate_tokens(json.dumps([messages, tools])),
            answer_tokens=self.ANSWER_TOKENS,
        )


def dry_run(cases: list[Case], runs: int, tokens: int, requests: int, folder: Path) -> list[str]:
    """Play the final test with the fake model and a clock that jumps a day at each stop."""
    clock = [0.0]
    asked = 0
    days: list[str] = []
    while True:
        model = FakeModel()
        budget = Budget(folder, tokens, requests, lambda: clock[0])  # all read again from disk
        stopped = go(folder, cases, cases[0], runs, model, budget, "dry run")
        used, sent = budget.used()
        asked += model.asked
        done = sum(max(0, len(read(folder / f"{name}.jsonl")) - 1) for name in MODEL_APPROACHES)
        days.append(f"day {len(days) + 1}: {used:,} tokens, {sent} requests, {done} answers saved")
        if used > tokens or sent > requests:
            raise AssertionError("over the limit")
        if stopped is None:
            break
        if not model.asked:
            raise SystemExit(f"these limits are too small to go on: {stopped}")
        clock[0] += DAY + 1
    calls = [row for path in folder.glob(f"*{CALLS}") for row in read(path)]
    for name in MODEL_APPROACHES:
        rows = read(folder / f"{name}.jsonl")[1:]
        keys = {(row["id"], row["run"]) for row in rows}
        if not len(rows) == len(keys) == len(cases) * runs:
            raise AssertionError(f"{name}: an answer is missing or there twice")
    if asked != len(calls):
        raise AssertionError("a call was made twice")
    total = sum(r["reply"]["prompt_tokens"] + r["reply"]["answer_tokens"] for r in calls)
    return [*days, f"{len(days)} days, {total:,} tokens, {asked} requests, no call made twice"]


def estimate(cases: list[Case], tokens: int, requests: int) -> str:
    """The upper bound. Only sizes are used, no answers."""
    worst = RUNS * sum(worst_case(name, case) for name in MODEL_APPROACHES for case in cases)
    calls = RUNS * len(cases) * (2 + investigator.MAX_STEPS + 2)
    days = max(math.ceil(worst / tokens), math.ceil(calls / requests))
    return f"at most {worst:,} tokens and {calls:,} requests, so {days} days or a little more"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--tokens-per-day", type=int, required=True)
    parser.add_argument("--requests-per-day", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="fake model, development set")
    mode.add_argument("--estimate", action="store_true", help="show the upper bound and stop")
    args = parser.parse_args()
    tokens, requests = args.tokens_per_day, args.requests_per_day
    if tokens <= 0 or requests <= 0:
        parser.error("the limits have to be above 0")
    everything = load_cases()
    dev, test = ([case for case in everything if case.split == s] for s in ("dev", "test"))
    if args.estimate:
        print(estimate(test, tokens, requests))
        return 0
    if args.dry_run:
        # 27 x 5 development incidents are as many as 45 x 3 test incidents.
        with tempfile.TemporaryDirectory() as folder:
            runs = RUNS * len(test) // len(dev)
            print(*dry_run(dev, runs, tokens, requests, Path(folder)), sep="\n")
        return 0
    if found := frozen.changed():
        parser.error(f"changed since the freeze: {', '.join(found)}")
    model = llm.Groq(os.environ.get(llm.KEY_VARIABLE, ""), MODEL)
    budget = Budget(FOLDER, tokens, requests)
    print(f"started {time.strftime('%Y-%m-%d %H:%M')}", flush=True)
    stopped = go(FOLDER, test, dev[0], RUNS, model, budget, frozen.digest())
    used, sent = budget.used()
    print(f"{used:,} tokens and {sent} requests in the last 24 hours")
    if stopped:
        print(f"stopped: {stopped}\nEverything so far is saved. Start the same command later.")
        return 1
    print(write_reports(FOLDER))
    return 0


if __name__ == "__main__":
    sys.exit(main())
