from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lab import check
from lab.check import Case
from lab.plan import incidents
from weirwatch.incident import Incident, LogLine, new_id

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def make_cases(text: str = "connection refused") -> list[Case]:
    cases = []
    for _, split, fault, setup in incidents():
        item = Incident(
            id=new_id(),
            start=START,
            end=START + timedelta(seconds=45),
            config={},
            logs=[LogLine(id="L1", time=START, data={"error": text})],
            metrics=[],
        )
        cases.append(Case(split, item, {"id": item.id, "fault": fault, "setup": setup}))
    return cases


def test_complete_incidents_have_no_problems() -> None:
    assert check.problems(make_cases()) == []


@pytest.mark.parametrize("hint", ["server_killed", "fault injected", "lab/server.py"])
def test_hints_are_found(hint: str) -> None:
    assert len(check.problems(make_cases(hint))) == 72


def test_missing_and_mixed_up_incidents_are_found() -> None:
    cases = make_cases()
    assert "missing" in check.problems(cases[1:])[0]
    swapped = [Case(cases[0].split, cases[1].incident, cases[0].label), *cases[1:]]
    assert len(check.problems(swapped)) == 2


def test_shortcut_that_knows_the_answer_is_noticed() -> None:
    cases = make_cases()
    assert check.shortcut_score(cases, lambda case: case.label["fault"]) == (45, 45)
    assert check.shortcut_score(cases, lambda case: None) == (10, 45)


def test_weirwatch_never_reads_labels() -> None:
    for path in Path("src/weirwatch").glob("*.py"):
        text = path.read_text()
        assert "labels" not in text.replace("{labels}", "")
        assert "from lab" not in text
        assert "import lab" not in text
