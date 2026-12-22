from pathlib import Path
from typing import Any

import pytest

from lab import score
from lab.check import load_cases


def row(expected: str, given: str, server: str | None = None, **extra: Any) -> dict[str, Any]:
    answer = {"cause": given, "affected_server": server, "evidence": [1, 2]}
    return {
        "id": "x",
        "expected": expected,
        "expected_server": "s1" if expected == "slow_server" else None,
        "answer": answer,
        "invalid_evidence": [],
        "seconds": 1,
        "tokens": 10,
    } | extra


def test_report_counts_everything() -> None:
    text = score.report(
        [
            row("slow_server", "slow_server", "s1"),
            row("slow_server", "slow_server", "s2"),
            row("slow_server", "unknown", invalid_evidence=["no line"]),
            row("no_incident", "slow_server", "s1", seconds=3, tokens=50),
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
        "- `x`: `unknown` instead of `slow_server`",
    ):
        assert line in text


def test_approach_sees_only_the_incident() -> None:
    case = next(case for case in load_cases() if case.split == "dev")
    seen = []

    def approach(*args: Any) -> Any:
        seen.append(args)
        return score.APPROACHES["rules"](*args)

    result = score.run(case, approach, 1)
    assert seen == [(case.incident,)]
    assert result["id"] == case.incident.id


def test_test_set_needs_an_extra_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(score, "EVALS", tmp_path)
    monkeypatch.setattr("sys.argv", ["score", "--approach", "rules", "--split", "test"])
    with pytest.raises(SystemExit):
        score.main()
    assert "one final run" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
