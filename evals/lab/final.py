"""The one final test on the test set, in evals/:

uv run python -m lab.final --dry-run    plays all of it with a fake model and a fake clock
uv run python -m lab.final --trial      asks the real model about one development incident
uv run python -m lab.final              starts the test, or goes on where it stopped
uv run python -m lab.final --progress   shows how far it is

The main result is one run over all incidents. After it, a few incidents that were drawn before
are asked again, to see if the answers change. That is reported separately.

It waits for the limits per minute and stops before a limit per day. Start the same command
again on the next day.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from lab import frozen, repeats
from lab.check import EVALS, Case, load_cases
from lab.saved import CALLS, DAY, MINUTE, Budget, Limits, SavedModel, read
from lab.score import MODEL_APPROACHES, Row, collect, given_cause, measures, report, version
from weirwatch import answer, llm
from weirwatch.incident import Incident

FOLDER = EVALS / "results" / "final"
MODEL = llm.DEFAULT_MODEL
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
            return (
                f"no usable answer in the trial of {name}, so this needs a fix first: "
                f"{rows[0]['failure']}"
            )
    return None


def go(
    folder: Path,
    cases: list[Case],
    again: list[str],
    model: llm.Model,
    budget: Budget,
    freeze: str,
) -> str | None:
    """Do what is missing. Return why it stopped, or None if everything is finished."""
    folder.mkdir(parents=True, exist_ok=True)
    split = cases[0].split
    about = _about("rules", split, freeze)
    collect(cases, answer.by_rules, 1, folder / "rules.jsonl", about, 0)
    chosen = [case for case in cases if case.incident.id in again]
    if len(chosen) != len(again):
        raise SystemExit("an incident to repeat is not in the set")
    for number in range(1, 2 + repeats.AGAIN):  # run 1 is the main one, and finished first
        for name in MODEL_APPROACHES:
            about = _about(name, split, freeze)
            some = cases if number == 1 else chosen
            _, stopped = _ask(folder, name, name, some, number, about, model, budget)
            if stopped:
                return stopped
        if number == 1:
            write_main(folder)
    write_repeats(folder, again)
    return None


def write_main(folder: Path) -> None:
    """Write one report per approach and a comparison. Only run 1 counts."""
    results = {
        name: [row for row in read(folder / f"{name}.jsonl")[1:] if row["run"] == 1]
        for name in NAMES
    }
    for name, rows in results.items():
        (folder / f"{name}.md").write_text(f"# {name}, main run\n\n{report(rows)}")
    columns = {name: measures(rows) for name, rows in results.items()}
    lines = ["# Final test: one run per incident", ""]
    lines += [f"| Measure | {' | '.join(NAMES)} |", "|---|---:|---:|---:|"]
    lines += [
        f"| {measure} | {' | '.join(columns[name][measure] for name in NAMES)} |"
        for measure in columns["rules"]
    ]
    calls = [row for name in MODEL_APPROACHES for row in read(folder / f"{name}{CALLS}")]
    failed = sum("no_answer" in row for row in calls if row["run"] == 1)
    lines += ["", f"Requests without an answer, from limits or lost connections: {failed}."]
    lines += ["They were asked again and are not part of the results."]
    (folder / "final.md").write_text("\n".join(lines) + "\n")


def write_repeats(folder: Path, again: list[str]) -> None:
    """Show if the answers change. Nothing here is part of the main result."""
    lines = [f"# Repeats: {len(again)} incidents, asked {1 + repeats.AGAIN} times each", ""]
    lines += ["The first answer is the one of the main run.", ""]
    for name in MODEL_APPROACHES:
        rows = [row for row in read(folder / f"{name}.jsonl")[1:] if row["id"] in again]
        lines += [f"## {name}", "", "| Incident | Correct | Answers | Same |", "|---|---|---|---|"]
        same = 0
        for incident in again:
            found = sorted((r for r in rows if r["id"] == incident), key=lambda r: int(r["run"]))
            given = [_named(given_cause(r), r["diagnosis"]["affected_server"]) for r in found]
            right = _named(found[0]["expected"], found[0]["expected_server"])
            same += len(set(given)) == 1
            yes = "yes" if len(set(given)) == 1 else "no"
            lines.append(f"| `{incident}` | {right} | {'; '.join(given)} | {yes} |")
        lines += ["", f"Same cause and server every time: {same} of {len(again)}.", ""]
    (folder / "repeats.md").write_text("\n".join(lines))


def _named(cause: str, server: str | None) -> str:
    return cause if cause == "failed" or not server else f"{cause}, {server}"


def progress(folder: Path, cases: int, budget: Budget) -> str:
    """Say how far the test is, without saying how good the answers are."""
    lines = []
    for name in MODEL_APPROACHES:
        runs = [row["run"] for row in read(folder / f"{name}.jsonl")[1:]]
        main_run = runs.count(1)
        more = repeats.COUNT * repeats.AGAIN
        lines.append(f"{name:13} main {main_run}/{cases}, repeats {len(runs) - main_run}/{more}")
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


def dry_run(cases: list[Case], again: list[str], limits: Limits, folder: Path) -> list[str]:
    """Play the test. Each day it is started at the same hour, and read again from the disk."""
    clock = Clock()
    model = FakeModel(clock, limits)
    lines: list[str] = []
    day = 0
    main_day = 0
    while True:
        clock.time = max(clock.time, day * DAY)
        day += 1
        begin, asked, before = clock.time, model.asked, len(_calls(folder))
        budget = Budget(folder, limits, clock.now, clock.sleep)
        stopped = go(folder, cases, again, model, budget, "")
        lines.append(
            f"day {day}: {model.asked - asked} requests, {_tokens(_calls(folder)[before:]):,} "
            f"tokens, {(clock.time - begin) / 60:.0f} minutes"
        )
        if not main_day and (folder / "final.md").exists():
            main_day = day
        if stopped is None:
            break
        if model.asked == asked:
            raise SystemExit(f"these limits are too small to go on: {stopped}")
    calls = _calls(folder)
    for text, some in (
        (f"main run, done on day {main_day}", [row for row in calls if row["run"] == 1]),
        (f"repeats, done on day {day}", [row for row in calls if row["run"] > 1]),
        *((name, [r for r in calls if r["file"] == f"{name}{CALLS}"]) for name in MODEL_APPROACHES),
        ("in total", calls),
    ):
        lines.append(f"{text}: {len(some)} requests, {_tokens(some):,} tokens")

    answered = [(r["file"], r["id"], r["run"], r["call"]) for r in calls if "reply" in r]
    wanted = {(case.incident.id, 1) for case in cases}
    wanted |= {(incident, 2 + n) for incident in again for n in range(repeats.AGAIN)}
    rows = [read(folder / f"{name}.jsonl")[1:] for name in MODEL_APPROACHES]
    problems = {
        "a call was answered twice": len(set(answered)) != len(answered),
        "a request was not saved": len(calls) != model.asked,
        "a failed request is missing": len(answered) + model.failed != model.asked,
        "a failed request became an answer": any(r["source"] != "llm" for f in rows for r in f),
        "an answer is missing or there twice": any(
            sorted((row["id"], row["run"]) for row in found) != sorted(wanted) for found in rows
        ),
        "a repeat came before the end of the main run": max(
            row["time"] for row in calls if row["run"] == 1
        )
        > min(row["time"] for row in calls if row["run"] > 1),
    }
    if found := [text for text, wrong in problems.items() if wrong]:
        raise AssertionError(found)
    return [*lines, f"{model.failed} requests failed on purpose. All limits kept, nothing twice."]


def _tokens(calls: list[Row]) -> int:
    return sum(row["tokens"] for row in calls)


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
            cases = stand_ins(dev, len(test))
            again = [case.incident.id for case in cases[: repeats.COUNT]]
            print(*dry_run(cases, again, limits, Path(folder)), sep="\n")
        return 0
    budget = Budget(FOLDER.parent, limits)  # with all earlier trials
    if args.progress:
        print(progress(FOLDER, len(test), budget))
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
        stopped = go(FOLDER, test, repeats.saved(), model, budget, freeze)
    print(progress(FOLDER, len(test), budget))
    if stopped:
        print(
            f"stopped: {stopped}\n"
            "Every reply is saved. After a limit or a lost connection, start this again."
        )
        return 1
    print("finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
