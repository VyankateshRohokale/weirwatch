"""Checks the recorded incidents for mistakes and for hints that give a label away."""

import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lab import truth
from lab.plan import SETUPS, Plan, incidents
from weirwatch.incident import SUFFIX, Incident, load

EVALS = Path(__file__).parent.parent
# Words that only the test setup uses. "healthy" is a normal word in Loadweir's log.
_HINTS = re.compile(
    "|".join([*(SETUPS.keys() - {"healthy"}), "faults", "inject", "chaos", r"\blab\b"])
)


@dataclass(frozen=True)
class Case:
    split: str
    incident: Incident
    label: dict[str, Any]


def load_cases(folder: Path = EVALS) -> list[Case]:
    cases = []
    for path in sorted(folder.glob(f"incidents/*/*{SUFFIX}")):
        split = path.parent.name
        label_path = folder / "labels" / split / (path.name.removesuffix(SUFFIX) + ".json")
        cases.append(Case(split, load(path), json.loads(label_path.read_text())))
    return cases


def problems(cases: list[Case]) -> list[str]:
    found = []
    wanted: Counter[tuple[str, str, str]] = Counter(
        (split, fault, setup) for _, split, fault, setup in incidents()
    )
    actual: Counter[tuple[str, str, str]] = Counter(
        (c.split, c.label["fault"], c.label["setup"]) for c in cases
    )
    if wanted != actual:
        found.append(f"missing {wanted - actual}, too many {actual - wanted}")
    if len({case.incident.id for case in cases}) != len(cases):
        found.append("an ID is used twice")
    for case in cases:
        if case.label["id"] != case.incident.id:
            found.append(f"{case.incident.id}: the label belongs to {case.label['id']}")
        plan = Plan(**case.label["plan"])
        if why := truth.problem(plan, case.incident, case.label["injected_at"]):
            found.append(f"{case.incident.id} does not show {plan.fault}: {why}")
        if hint := _HINTS.search(case.incident.model_dump_json()):
            found.append(f"{case.incident.id} contains {hint[0]!r}")
    return found


def _setup(case: Case) -> object:
    return "backends" in case.incident.config


def _config(case: Case) -> object:
    config = case.incident.config
    scale, provision = config.get("autoscale"), config.get("provision")
    if isinstance(scale, dict) and isinstance(provision, dict):
        return config["algorithm"], provision["count"], scale["max"]
    backends = config["backends"]
    assert isinstance(backends, list)
    return tuple(b["weight"] for b in backends if isinstance(b, dict))


SHORTCUTS: dict[str, Callable[[Case], object]] = {
    "always the same answer": lambda case: None,
    "fixed or scaled setup": _setup,
    "whole config": _config,
    "time of recording, by 2 minutes": lambda case: int(case.incident.start.timestamp()) // 120,
}


def shortcut_score(cases: list[Case], look_at: Callable[[Case], object]) -> tuple[int, int]:
    """Learn the most common fault per value on the development set, then guess the test set."""
    seen: defaultdict[object, Counter[str]] = defaultdict(Counter)
    overall: Counter[str] = Counter()
    for case in cases:
        if case.split == "dev":
            seen[look_at(case)][case.label["fault"]] += 1
            overall[case.label["fault"]] += 1
    test = [case for case in cases if case.split == "test"]
    right = sum(
        (seen.get(look_at(case)) or overall).most_common(1)[0][0] == case.label["fault"]
        for case in test
    )
    return right, len(test)


def main() -> int:
    cases = load_cases()
    found = problems(cases)
    print(f"{len(cases)} incidents, {len(found)} problems", *found, sep="\n")
    print("\nCorrect test answers without looking at any log or metric:")
    for name, look_at in SHORTCUTS.items():
        right, total = shortcut_score(cases, look_at)
        print(f"  {name:32} {right:2} of {total}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
