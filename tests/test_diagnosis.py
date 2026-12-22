from typing import Any

import pytest
from helpers import build
from pydantic import ValidationError

from weirwatch.diagnosis import Diagnosis, invalid_evidence

GOOD: dict[str, Any] = {
    "cause": "server_killed",
    "affected_server": "s1",
    "confidence": "high",
    "evidence": [{"kind": "log", "id": "L1"}],
    "explanation": "",
    "suggested_fix": "",
}


def test_a_cause_needs_evidence_and_no_incident_has_no_server() -> None:
    Diagnosis.model_validate(GOOD)
    Diagnosis.model_validate(
        GOOD | {"cause": "no_incident", "affected_server": None, "evidence": []}
    )
    changes: list[dict[str, Any]] = [
        {"evidence": []},
        {"cause": "unknown"},
        {"cause": "gremlins"},
        {"confidence": 0.9},
        {"command": "rm -rf /"},
        {"evidence": [{"kind": "log", "id": "L1"}] * 21},
    ]
    for change in changes:
        with pytest.raises(ValidationError):
            Diagnosis.model_validate(GOOD | change)


def metric(stat: str, value: float, begin: float = 0, stop: float = 45) -> dict[str, Any]:
    return {
        "kind": "metric",
        "series": "x",
        "stat": stat,
        "from_second": begin,
        "to_second": stop,
        "value": value,
    }


@pytest.mark.parametrize(
    ("evidence", "ok"),
    [
        ({"kind": "log", "id": "L1"}, True),
        ({"kind": "log", "id": "L2"}, False),
        (metric("first", 100), True),
        (metric("last", 400), True),
        (metric("min", 50), True),
        (metric("max", 400), True),
        (metric("increase", 300), True),
        (metric("increase", 298), True),  # rounded
        (metric("increase", 290), False),
        (metric("last", 50, stop=3), True),
        (metric("last", 400, stop=3), False),
        (metric("last", 400, begin=40), False),  # no samples there
        (metric("last", 400) | {"series": "y"}, False),
    ],
)
def test_evidence_is_checked_against_the_incident(evidence: dict[str, Any], ok: bool) -> None:
    item = build([(1, {"event": "retry"})], {"x": [100, 50, 400]})
    answer = Diagnosis.model_validate(GOOD | {"evidence": [evidence]})
    assert (invalid_evidence(answer, item) == []) == ok
