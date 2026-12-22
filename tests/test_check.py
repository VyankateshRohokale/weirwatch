from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lab import check, truth
from lab.check import Case
from lab.plan import incidents, make
from weirwatch.incident import Incident, LogLine, new_id

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def make_cases(text: str = "connection refused") -> list[Case]:
    cases = []
    for number, split, fault, setup in incidents():
        item = Incident(
            id=new_id(),
            start=START,
            end=START + timedelta(seconds=45),
            config={},
            logs=[LogLine(id="L1", time=START, data={"error": text})],
            metrics=[],
        )
        label = {"id": item.id, "fault": fault, "setup": setup, "injected_at": 10}
        cases.append(Case(split, item, label | {"plan": asdict(make(number, 0))}))
    return cases


@pytest.fixture
def no_truth(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules for each fault have their own tests."""
    monkeypatch.setattr(truth, "problem", lambda *_: None)


def test_recorded_incidents_have_no_problems() -> None:
    assert check.problems(check.load_cases()) == []


@pytest.mark.usefixtures("no_truth")
def test_complete_incidents_have_no_problems() -> None:
    assert check.problems(make_cases()) == []


@pytest.mark.usefixtures("no_truth")
@pytest.mark.parametrize("hint", ["server_killed", "fault injected", "lab/server.py"])
def test_hints_are_found(hint: str) -> None:
    assert len(check.problems(make_cases(hint))) == 72


@pytest.mark.usefixtures("no_truth")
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
