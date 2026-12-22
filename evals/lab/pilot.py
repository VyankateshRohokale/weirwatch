"""One last check with the real model before the final test, in evals/:

uv run python -m lab.pilot --draw   saves the list of development incidents
uv run python -m lab.pilot          asks both approaches with a model about them
uv run python -m lab.pilot --show   shows what came out

It looks for technical problems. It is no result, and no part of the final test.
"""

import argparse
import json
import os
import random
import sys
from typing import Any

from lab import frozen
from lab.check import EVALS, Case, load_cases
from lab.final import MODEL, _about, _ask
from lab.plan import SETUPS
from lab.saved import CALLS, Budget, Limits, read
from lab.score import MODEL_APPROACHES, given_cause
from weirwatch import llm

FOLDER = EVALS / "results" / "pilot"
LIST = FOLDER / "incidents.json"
SEED = 2026
KNOWN = {"healthy", "server_killed"}  # no cause, and already tried


def draw(cases: list[Case]) -> list[dict[str, str]]:
    """A slow server and 4 other causes at random, with one random incident for each."""
    pick = random.Random(SEED)
    others = sorted(SETUPS.keys() - KNOWN - {"slow_server"})
    chosen = []
    for fault in ["slow_server", *pick.sample(others, 4)]:
        ids = sorted(case.incident.id for case in cases if case.label["fault"] == fault)
        chosen.append({"id": pick.choice(ids), "fault": fault})
    return chosen


def show(cases: list[Case]) -> str:
    lines = []
    for name in MODEL_APPROACHES:
        rows = {row["id"]: row for row in read(FOLDER / f"{name}.jsonl")[1:]}
        calls = read(FOLDER / f"{name}{CALLS}")
        for case in cases:
            key = case.incident.id
            some = [call for call in calls if call["id"] == key]
            if key not in rows:
                lines.append(f"{name} {key}: not finished, {len(some)} requests")
                continue
            row = rows[key]
            server = row["diagnosis"]["affected_server"]
            right = given_cause(row) == row["expected"] and server == row["expected_server"]
            lines.append(
                f"{name} {key}: {'correct' if right else 'WRONG'}, {given_cause(row)} {server}, "
                f"expected {row['expected']} {row['expected_server']}, {len(some)} requests, "
                f"{sum(call['tokens'] for call in some):,} tokens counted, "
                f"{row['prompt_tokens'] + row['answer_tokens']:,} reported"
            )
            replies: list[dict[str, Any]] = [call.get("reply") or {} for call in some]
            errors = [reply["error"] for reply in replies if reply.get("error")]
            errors += [call["no_answer"] for call in some if "no_answer" in call]
            lines += [f"    refused: {error}" for error in errors]
            lines += [f"    sent back: {text}" for text in row["rejected"]]
            lines += [f"    invalid evidence: {text}" for text in row["invalid_evidence"]]
            if row["failure"]:
                lines.append(f"    failure: {row['failure']}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--draw", action="store_true")
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    dev = {case.incident.id: case for case in load_cases() if case.split == "dev"}
    if args.draw:
        FOLDER.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"seed": SEED, "incidents": draw(list(dev.values()))}, indent=2)
        LIST.write_text(text + "\n", newline="\n")
        print(text)
        return 0
    cases = [dev[item["id"]] for item in json.loads(LIST.read_text())["incidents"]]
    if args.show:
        print(show(cases))
        return 0
    if found := frozen.changed():
        parser.error(f"changed since the freeze: {', '.join(found)}")
    model = llm.Groq(os.environ.get(llm.KEY_VARIABLE, ""), MODEL, attempts=1)
    budget = Budget(FOLDER.parent, Limits())
    for case in cases:
        for name in MODEL_APPROACHES:
            about = _about(name, "pilot", frozen.digest())
            _, stopped = _ask(FOLDER, name, name, [case], 1, about, model, budget)
            print(f"{case.incident.id} {name}: {stopped or 'done'}", flush=True)
            if stopped:
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
