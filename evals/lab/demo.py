"""Builds the demo, in evals/: uv run python -m lab.demo --out ../site

Static pages that replay saved answers. Nothing here asks a model or needs a key.
"""

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any

from lab.check import EVALS, Case, load_cases
from lab.saved import read
from weirwatch.answer import Result
from weirwatch.page import document, html, text

REPO = "https://github.com/VyankateshRohokale/weirwatch"
NOT_TESTED = "not tested yet"
AI = {"single": "AI model, one question", "investigator": "AI model, step by step"}
NOTES = {
    "dev": "The rules were written while looking at these recordings. So their answers here show "
    "how Weirwatch works, not how good it is.",
    "test": "These recordings were kept apart and used for one final test only.",
}


def answers(folder: Path, split: str, approach: str) -> dict[str, Result]:
    """Return the saved answers of the first run, or none if there was no test yet."""
    path = folder / "final" / f"{approach}.jsonl" if split == "test" else None
    rows: list[dict[str, Any]] = read(path or folder / f"{approach}-dev.jsonl")[1:]
    return {row["id"]: Result.model_validate(row) for row in rows if row["run"] == 1}


def examples(cases: list[Case], split: str) -> list[Case]:
    """The first recording of each fault by ID, so that nobody picks the nicest ones."""
    first: dict[str, Case] = {}
    for case in sorted(cases, key=lambda case: case.incident.id):
        if case.split == split:
            first.setdefault(case.label["fault"], case)
    return [first[fault] for fault in sorted(first)]


def _facts(facts: dict[str, str]) -> str:
    return (
        "<dl>" + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts.items()) + "</dl>"
    )


def _said(result: Result | None) -> str:
    if result is None:
        return NOT_TESTED
    if result.source == "fallback":
        return "no usable answer"
    server = result.diagnosis.affected_server
    return text(result.diagnosis.cause + (f", {server}" if server else ""))


def _truth(case: Case) -> str:
    server = case.label["affected_server"]
    return text(case.label["fault"] + (f", {server}" if server else ""))


def build(cases: list[Case], results: Path, split: str, out: Path) -> int:
    """Write the site and return the number of incidents."""
    rules = answers(results, split, "rules")
    models = {name: answers(results, split, name) for name in AI}
    out.mkdir(parents=True, exist_ok=True)
    items = []
    chosen = examples(cases, split)
    for case in chosen:
        name = case.incident.id
        facts = {"What really happened": _truth(case)}
        links = {}
        for approach, title in AI.items():
            result = models[approach].get(name)
            facts[title] = _said(result)
            if result:
                facts[title] += f' (<a href="{name}-{approach}.html">details</a>)'
                links[approach] = result
        extra = (
            f"<section><h2>Compare</h2>{_facts(facts)}</section>"
            '<p><a href="index.html">All incidents</a></p>'
        )
        pages = {f"{name}.html": rules[name]}
        pages |= {f"{name}-{approach}.html": result for approach, result in links.items()}
        for file, result in pages.items():
            (out / file).write_text(html(case.incident, result, extra), encoding="utf-8")
        shown = {"What really happened": _truth(case), "Fixed rules, no AI": _said(rules[name])}
        shown |= {title: _said(models[approach].get(name)) for approach, title in AI.items()}
        items.append(
            f'<section><h2><a href="{name}.html">Incident {name}</a></h2>{_facts(shown)}</section>'
        )
    body = (
        "<h1>Weirwatch</h1>"
        "<p>Finds the likely cause of load balancer incidents and shows its evidence. "
        f"Pick a recording to see the answer. {NOTES[split]}</p>"
        '<p class="soft">This is a replay of saved answers: nothing runs when you open a page. '
        "The incidents were recorded from a real "
        '<a href="https://github.com/VyankateshRohokale/loadweir">Loadweir</a> with faults '
        "injected on purpose. Shown is the first recording of each kind. "
        f'<a href="{REPO}">Source code</a></p>'
    )
    (out / "index.html").write_text(document("Demo", body + "".join(items)), encoding="utf-8")
    return len(chosen)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True, help="a new folder")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    args = parser.parse_args()
    if args.out.exists():
        if not (args.out / "index.html").exists():
            parser.error(f"{args.out} exists and is not an old demo")
        shutil.rmtree(args.out)
    count = build(load_cases(), EVALS / "results", args.split, args.out)
    print(f"{count} incidents in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
