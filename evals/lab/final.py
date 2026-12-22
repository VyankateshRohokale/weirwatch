"""The one final test on the test set, in evals/:

uv run python -m lab.final --dry-run    plays all of it with a fake model and a fake clock
uv run python -m lab.final --trial      asks the real model about one development incident
uv run python -m lab.final              starts the test, or goes on where it stopped
uv run python -m lab.final --progress   shows how far it is

It waits for the limits per minute and stops before a limit per day. Start the same command
again on the next day.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from lab import frozen
from lab.check import EVALS, Case, load_cases
from lab.saved import CALLS, DAY, MINUTE, Budget, Limits, SavedModel, read
from lab.score import MODEL_APPROACHES, Row, collect, measures, report, version
from weirwatch import answer, llm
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


def _about(name: str, split: str, freeze: str) -> Row:
    asks = name in MODEL_APPROACHES
    return {
        "approach": name,
        "split": split,
        "model": MODEL if asks else None,
        "version": version(name) if asks else None,
        "frozen": freeze,
    }


def try_out(folder: Path, case: Case, model: llm.Model, budget: Budget, freeze: str) -> str | None:
    """Ask about one development incident. A technical mistake must not use up the test set."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in MODEL_APPROACHES:
        about = _about(name, "trial", freeze)
        rows, stopped = _ask(folder, f"trial-{name}", name, [case], 1, about, model, budget)
        if stopped:
            return stopped
        if rows[0]["source"] != "llm":
            return f"no usable answer in the trial of {name}: {rows[0]['failure']}"
    return None


def go(
    folder: Path, cases: list[Case], runs: int, model: llm.Model, budget: Budget, freeze: str
) -> str | None:
    """Do what is missing. Return why it stopped, or None if everything is finished."""
    folder.mkdir(parents=True, exist_ok=True)
    split = cases[0].split
    about = _about("rules", split, freeze)
    collect(cases, answer.by_rules, 1, folder / "rules.jsonl", about, 0)
    for number in range(1, runs + 1):  # run by run, so that all approaches are compared early
        for name in MODEL_APPROACHES:
            about = _about(name, split, freeze)
            _, stopped = _ask(folder, name, name, cases, number, about, model, budget)
            if stopped:
                return stopped
        write_reports(folder, number, runs)
    return None


def write_reports(folder: Path, done: int, runs: int) -> None:
    """Write one report per approach and a comparison, of the runs that are complete."""
    results = {
        name: [row for row in read(folder / f"{name}.jsonl")[1:] if row["run"] <= done]
        for name in NAMES
    }
    for name, rows in results.items():
        (folder / f"{name}.md").write_text(f"# {name}, test set\n\n{report(rows)}")
    columns = {name: measures(rows) for name, rows in results.items()}
    lines = [f"# Final test, {done} of {runs} runs of the model", ""]
    lines += [f"| Measure | {' | '.join(NAMES)} |", "|---|---:|---:|---:|"]
    for measure in columns[NAMES[-1]]:
        cells = [columns[name].get(measure, "one run") for name in NAMES]
        lines.append(f"| {measure} | {' | '.join(cells)} |")
    calls = [row for name in MODEL_APPROACHES for row in read(folder / f"{name}{CALLS}")]
    failed = sum("no_answer" in row for row in calls if row["run"] <= done)
    lines += ["", f"Requests without an answer, from limits or lost connections: {failed}."]
    lines += ["They were asked again and are not part of the results."]
    (folder / "final.md").write_text("\n".join(lines) + "\n")


def progress(folder: Path, cases: int, runs: int, budget: Budget) -> str:
    """Say how far the test is, without saying how good the answers are."""
    lines = []
    for name in MODEL_APPROACHES:
        done = Counter(row["run"] for row in read(folder / f"{name}.jsonl")[1:])
        counts = ", ".join(f"run {n}: {done[n]}/{cases}" for n in range(1, runs + 1))
        lines.append(f"{name:13} {counts}")
    calls = [row for path in folder.glob(f"*{CALLS}") for row in read(path)]
    requests, tokens = budget.used()
    limits = budget.limits
    lines += [
        f"in total      {len(calls)} requests, {sum(row['tokens'] for row in calls):,} tokens",
        f"last 24 hours {requests} of {limits.requests_per_day} requests, "
        f"{tokens:,} of {limits.tokens_per_day:,} tokens",
    ]
    return "\n".join(lines)


class FakeModel:
    """Looks four times and then finds nothing. It knows no answers and uses no network.

    With a clock it also plays a strict provider: it checks the four limits by itself, and
    some requests fail with a limit or a lost connection.
    """

    LOOKS: tuple[tuple[str, dict[str, Any]], ...] = (
        ("list_servers", {"to_second": 10}),
        ("list_servers", {"from_second": 30}),
        ("scaling_events", {}),
        ("search_logs", {"event": "health_changed"}),
    )
    ANSWER_TOKENS = 400
    SECONDS = 5.0

    def __init__(self, clock: "Clock | None" = None, limits: Limits | None = None) -> None:
        self.asked = self.failed = 0
        self._clock, self._limits = clock, limits or Limits()
        self._seen: list[tuple[float, int]] = []

    def ask(self, messages: list[llm.Message], tools: list[llm.Tool], force: str | None) -> Any:
        self.asked += 1
        prompt = llm.estimate_tokens(json.dumps([messages, tools]))
        if self._clock:
            self._check(prompt + llm.MAX_ANSWER_TOKENS)
            self._clock.sleep(self.SECONDS)
            broken = self.asked % 40 == 0 or self.asked % 55 == 0
            self._seen.append((self._clock.now(), 0 if broken else prompt + self.ANSWER_TOKENS))
            if broken:
                self.failed += 1
                error = "status 429: slow down" if self.asked % 40 == 0 else "no answer: OSError"
                raise llm.LLMError(error, temporary=True, wait=7)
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
            prompt_tokens=prompt,
            answer_tokens=self.ANSWER_TOKENS,
        )

    def _check(self, needed: int) -> None:
        assert self._clock
        limits = self._limits
        for window, requests, tokens in (
            (MINUTE, limits.requests_per_minute, limits.tokens_per_minute),
            (DAY, limits.requests_per_day, limits.tokens_per_day),
        ):
            recent = [used for at, used in self._seen if at > self._clock.now() - window]
            if len(recent) + 1 > requests or sum(recent) + needed > tokens:
                raise AssertionError(f"a limit was broken: {len(recent)} requests, {sum(recent)}")


class Clock:
    def __init__(self) -> None:
        self.time = 0.0

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds


def dry_run(cases: list[Case], runs: int, limits: Limits, folder: Path) -> list[str]:
    """Play the test. Each day it is started at the same hour, and read again from the disk."""
    clock = Clock()
    model = FakeModel(clock, limits)
    lines: list[str] = []
    day, finished = 0, 0
    while True:
        clock.time = max(clock.time, day * DAY)
        day += 1
        begin, before, calls = clock.time, model.asked, _calls(folder)
        stopped = go(folder, cases, runs, model, Budget(folder, limits, clock.now, clock.sleep), "")
        new = _calls(folder)[len(calls) :]
        asked = model.asked - before
        lines.append(
            f"day {day}: {asked} requests, {sum(row['tokens'] for row in new):,} tokens, "
            f"{(clock.time - begin) / 60:.0f} minutes"
        )
        rows = {name: read(folder / f"{name}.jsonl")[1:] for name in MODEL_APPROACHES}
        while finished < runs and all(
            sum(row["run"] == finished + 1 for row in found) == len(cases)
            for found in rows.values()
        ):
            finished += 1
            total = _calls(folder)
            lines.append(
                f"  {finished} run(s) complete on day {day}, after at most {len(total)} requests "
                f"and {sum(row['tokens'] for row in total):,} tokens"
            )
        if stopped is None:
            break
        if not asked:
            raise SystemExit(f"these limits are too small to go on: {stopped}")
    answered = [(r["file"], r["id"], r["run"], r["call"]) for r in _calls(folder) if "reply" in r]
    problems = {
        "a call was answered twice": len(set(answered)) != len(answered),
        "a request was not saved": len(_calls(folder)) != model.asked,
        "a failed request is missing": len(answered) + model.failed != model.asked,
        "a failed request became an answer": any(
            row["source"] != "llm" for found in rows.values() for row in found
        ),
        "an answer is missing or there twice": any(
            len(found) != len(cases) * runs
            or len({(r["id"], r["run"]) for r in found}) != len(found)
            for found in rows.values()
        ),
    }
    if found := [text for text, wrong in problems.items() if wrong]:
        raise AssertionError(found)
    return [*lines, f"{model.failed} requests failed on purpose. All limits kept, nothing twice."]


def _calls(folder: Path) -> list[Row]:
    found = [row | {"file": path.name} for path in folder.glob(f"*{CALLS}") for row in read(path)]
    return sorted(found, key=lambda row: float(row["time"]))


def stand_ins(dev: list[Case], count: int) -> list[Case]:
    """As many cases as in the test set, made of development incidents."""
    return [
        Case(
            case.split,
            case.incident.model_copy(update={"id": f"{case.incident.id}-{n}"}),
            case.label,
        )
        for n in range(count)
        for case in [dev[n % len(dev)]]
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    for name, value in vars(Limits()).items():
        option = f"--{name.replace('_', '-')}"
        parser.add_argument(option, type=int, default=value, help="default: %(default)s")
    mode = parser.add_mutually_exclusive_group()
    for name in ("dry-run", "trial", "progress"):
        mode.add_argument(f"--{name}", action="store_true")
    args = parser.parse_args()
    limits = Limits(**{name: getattr(args, name) for name in vars(Limits())})
    everything = load_cases()
    dev, test = ([case for case in everything if case.split == s] for s in ("dev", "test"))
    if args.dry_run:
        with tempfile.TemporaryDirectory() as folder:
            print(*dry_run(stand_ins(dev, len(test)), RUNS, limits, Path(folder)), sep="\n")
        return 0
    budget = Budget(FOLDER, limits)
    if args.progress:
        print(progress(FOLDER, len(test), RUNS, budget))
        return 0
    if not args.trial and (found := frozen.changed()):
        parser.error(f"changed since the freeze: {', '.join(found)}")
    try:
        # One attempt only: repeating is up to SavedModel, which counts and saves it.
        model = llm.Groq(os.environ.get(llm.KEY_VARIABLE, ""), MODEL, attempts=1)
    except llm.LLMError as err:
        parser.error(str(err))
    freeze = frozen.digest()
    print(f"started {time.strftime('%Y-%m-%d %H:%M')}", flush=True)
    stopped = try_out(FOLDER, dev[0], model, budget, freeze)
    if not stopped and not args.trial:
        stopped = go(FOLDER, test, RUNS, model, budget, freeze)
    print(progress(FOLDER, len(test), RUNS, budget))
    if stopped:
        print(f"stopped: {stopped}\nEverything so far is saved. Start the same command again.")
        return 1
    print("finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
