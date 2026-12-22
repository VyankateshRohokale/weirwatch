import pytest
from helpers import Event, build, requests
from pydantic import JsonValue

from weirwatch.diagnosis import invalid_evidence
from weirwatch.incident import Incident
from weirwatch.rules import diagnose

NORMAL = requests("s1", 20) + requests("s2", 20)
WEIGHTS: dict[str, JsonValue] = {
    "backends": [{"id": "s1", "weight": 1}, {"id": "s2", "weight": 4}, {"id": "s3"}]
}


def refused(server: str, count: int = 3) -> list[Event]:
    error = "dial tcp 127.0.0.1:9001: connect: connection refused"
    return [(20, {"event": "retry", "from_server": server, "error": error})] * count


def unhealthy(server: str, source: str, count: int = 2) -> list[Event]:
    data: dict[str, JsonValue] = {
        "event": "health_changed",
        "server_id": server,
        "to": "unhealthy",
        "source": source,
    }
    return [(20.0 + n, data) for n in range(count)]


def failed(server: str, status: int, count: int = 5) -> list[Event]:
    data: dict[str, JsonValue] = {
        "event": "request_completed",
        "server_id": server,
        "status": status,
        "server_ms": 20,
    }
    return [(20, data)] * count


SPIKE: list[Event] = [
    *NORMAL,
    *requests("s1", 20, begin=20, rate=10),
    (22.0, {"event": "server_added"}),
]
SPIKE_METRICS = {'loadweir_requests_total{code="200"}': [float(n * n) for n in range(23)]}
SLOW = [*requests("s1", 20), *requests("s2", 20, stop=15), *requests("s2", 90, begin=15)]


@pytest.mark.parametrize(
    ("item", "cause", "server"),
    [
        (build(NORMAL), "no_incident", None),
        (build([]), "no_incident", None),
        (build(NORMAL + refused("s2")), "server_killed", "s2"),
        (build(NORMAL + refused("s2", 2)), "no_incident", None),
        (build(NORMAL + unhealthy("s1", "active")), "flapping_health", "s1"),
        (build(NORMAL + unhealthy("s1", "passive")), "unknown", None),
        (build(NORMAL + failed("s1", 500)), "http_500s", "s1"),
        (build(NORMAL + failed("s1", 500) + failed("s2", 500)), "unknown", None),
        (build(NORMAL + failed("s1", 502)), "unknown", None),
        (build(SPIKE, SPIKE_METRICS), "traffic_spike", None),
        (build([*SPIKE, (30, {"event": "scale_blocked"})]), "autoscaler_at_max", None),
        (build([*NORMAL, (30, {"event": "scale_blocked"})]), "no_incident", None),
        (build(SLOW), "slow_server", "s2"),
        # The highest weight alone is not enough: this server was fast at first.
        (build(SLOW, config=WEIGHTS), "slow_server", "s2"),
        (build(requests("s1", 20) + requests("s2", 90), config=WEIGHTS), "bad_weights", "s2"),
        (build(requests("s1", 90) + requests("s2", 20), config=WEIGHTS), "slow_server", "s1"),
        # The killed server makes the autoscaler reach its maximum. The cause is what counts.
        (build([*SPIKE, *refused("s1"), (30, {"event": "scale_blocked"})]), "server_killed", "s1"),
    ],
)
def test_rules(item: Incident, cause: str, server: str | None) -> None:
    answer = diagnose(item)
    assert (answer.cause, answer.affected_server) == (cause, server)
    assert invalid_evidence(answer, item) == []


def test_server_that_never_answers_is_slow_and_not_fast() -> None:
    gave_up: dict[str, JsonValue] = {
        "event": "request_completed",
        "server_id": "s3",
        "status": 499,
        "server_ms": 0,
        "duration_ms": 4000,
    }
    events = [*NORMAL, *requests("s3", 20, stop=10), *[(30.0, gave_up)] * 6]
    answer = diagnose(build(events, config=WEIGHTS))
    assert (answer.cause, answer.affected_server) == ("slow_server", "s3")


def test_strange_logs_do_not_crash_the_rules() -> None:
    values: list[JsonValue] = [None, "x" * 5_000, -1, [], {"a": 1}, True]
    names = ("event", "server_id", "from_server", "status", "server_ms", "error", "to", "source")
    events: list[Event] = [
        (40, {"event": "request_completed", "server_id": "s1", name: value})
        for name in names
        for value in values
    ]
    diagnose(build(events * 5, config={"backends": [1, {"weight": "a"}, {"id": None}]}))
    diagnose(build(refused("s" * 5_000)))
