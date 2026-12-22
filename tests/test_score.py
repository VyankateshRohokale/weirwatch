import json
from pathlib import Path
from typing import Any

import pytest

from lab import score
from lab.check import load_cases
from weirwatch import answer, single
from weirwatch.llm import LLMError, Reply


def row(expected: str, given: str, server: str | None = None, **extra: Any) -> dict[str, Any]:
    diagnosis = {"cause": given, "affected_server": server, "evidence": [1, 2]}
    return {
        "id": "x",
        "run": 1,
        "source": "llm",
        "rejected": [],
        "expected": expected,
        "expected_server": "s1" if expected == "slow_server" else None,
        "diagnosis": diagnosis,
        "invalid_evidence": [],
        "seconds": 1,
        "prompt_tokens": 6,
        "answer_tokens": 4,
    } | extra


def test_report_counts_everything() -> None:
    text = score.report(
        [
            row("slow_server", "slow_server", "s1"),
            row("slow_server", "slow_server", "s2"),
            row("slow_server", "unknown", invalid_evidence=["no line"]),
            row("no_incident", "slow_server", "s1", seconds=3, prompt_tokens=46),
            row("no_incident", "no_incident"),
        ]
    )
    for line in (
        "| Correct cause | 3/5 (60%) |",
        "| Correct cause and server | 2/5 (40%) |",
        "| False alarms in healthy periods | 1/2 (50%) |",
        '| Answers "unknown" | 1/5 (20%) |',
        "| Invalid evidence | 1/10 (10%) |",
        "| Seconds per incident, median (highest) | 1.000 (3.000) |",
        "| Tokens per incident, mean | 18 |",
        "| `slow_server` | 2/3 (67%) | 2/3 (67%) |",
        "| `http_500s` | 0/0 | 0/0 |",
        "- `x`, run 1: `unknown` instead of `slow_server`",
    ):
        assert line in text


def test_approach_sees_only_the_incident() -> None:
    case = next(case for case in load_cases() if case.split == "dev")
    seen = []

    def approach(*args: Any) -> Any:
        seen.append(args)
        return answer.by_rules(*args)

    result = score.run(case, approach, 1)
    assert seen == [(case.incident,)]
    assert result["id"] == case.incident.id


def test_only_the_final_test_uses_the_test_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "results").mkdir()
    monkeypatch.setattr(score, "EVALS", tmp_path)
    monkeypatch.setattr("sys.argv", ["score", "--approach", "rules"])
    assert score.main() == 0
    rows = (tmp_path / "results" / "rules-dev.jsonl").read_text().splitlines()[1:]
    dev = {case.incident.id for case in load_cases() if case.split == "dev"}
    assert {json.loads(line)["id"] for line in rows} == dev


def test_report_shows_how_much_the_runs_differ() -> None:
    rows = [
        row("slow_server", "slow_server", "s1", id=name, run=run) for name in "ab" for run in (1, 2)
    ]
    rows[3]["diagnosis"] = rows[3]["diagnosis"] | {"cause": "unknown"}
    text = score.report(rows)
    assert "| Correct cause in each run | 2, 1 |" in text
    assert "| Same cause in every run | 1/2 (50%) |" in text


def test_rules_that_stand_in_for_the_model_are_no_success() -> None:
    text = score.report([row("slow_server", "slow_server", "s1", source="fallback")])
    for line in (
        "| Correct cause | 0/1 (0%) |",
        "| Correct cause and server | 0/1 (0%) |",
        "| No usable answer from the model | 1/1 (100%) |",
        "| Invalid evidence | 0/0 |",
        "`failed` instead of `slow_server`",
    ):
        assert line in text


def test_run_stops_at_a_limit_and_goes_on_later(tmp_path: Path) -> None:
    cases = [case for case in load_cases() if case.split == "dev"][:3]
    path = tmp_path / "x.jsonl"
    about = {"approach": "single", "model": "m", "version": "1"}
    asked = []

    class Limited:
        left = 2

        def ask(self, *_: Any) -> Reply:
            if self.left == 0:
                raise LLMError("daily limit", blocked=True)
            self.left -= 1
            values: dict[str, Any] = {
                "cause": "no_incident",
                "affected_server": None,
                "confidence": "low",
            }
            values |= {"evidence": [], "explanation": "", "suggested_fix": ""}
            return Reply(
                tool=answer.SUBMIT, arguments=json.dumps(values), prompt_tokens=9, answer_tokens=1
            )

    model = Limited()

    def approach(incident: Any) -> answer.Result:
        asked.append(incident.id)
        return single.diagnose(incident, model)

    rows, stopped = score.collect(cases, approach, 1, path, about, 10**9)
    assert (len(rows), stopped) == (2, "daily limit")
    model.left = 9
    rows, stopped = score.collect(cases, approach, 1, path, about, 10**9)
    assert (len(rows), stopped) == (3, None)
    ids = [case.incident.id for case in cases]
    assert asked == [*ids, ids[2]]  # finished ones are not asked again

    rows, stopped = score.collect(cases, approach, 2, path, about, 20)
    assert len(rows) == 3
    assert "--max-tokens" in str(stopped)
    with pytest.raises(SystemExit, match="another question"):
        score.collect(cases, approach, 1, path, about | {"version": "2"}, 10**9)
