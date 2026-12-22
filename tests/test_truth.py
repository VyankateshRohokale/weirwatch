from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue

from lab import truth
from lab.plan import Plan, incidents, make
from weirwatch.incident import Incident, LogLine, MetricSample, new_id

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def recording(events: list[dict[str, JsonValue]], healthy: int = 3, counted: int = -1) -> Incident:
    requests = sum(e["event"] == "request_completed" for e in events)
    name = 'loadweir_requests_total{code="200"}'
    end = START + timedelta(seconds=45)
    return Incident(
        id=new_id(),
        start=START,
        end=end,
        config={},
        logs=[
            LogLine(id=f"L{i + 1}", time=START + timedelta(seconds=30), data=event)
            for i, event in enumerate(events)
        ],
        metrics=[
            MetricSample(time=START),
            MetricSample(
                time=end,
                values={
                    name: requests if counted < 0 else counted,
                    'loadweir_servers{state="healthy"}': healthy,
                },
            ),
        ],
    )


def plan_for(fault: str) -> Plan:
    return make(next(n for n, _, f, _ in incidents() if f == fault), 0)


def request(server: str | None, status: int = 200, ms: float = 1) -> dict[str, JsonValue]:
    return {
        "event": "request_completed",
        "server_id": server,
        "status": status,
        "server_ms": ms,
    }


def change(server: str | None, to: str) -> dict[str, JsonValue]:
    return {"event": "health_changed", "server_id": server, "to": to}


FAULTS = sorted({fault for _, _, fault, _ in incidents()} - {"healthy"})


@pytest.mark.parametrize("fault", FAULTS)
def test_fault_without_an_effect_does_not_count(fault: str) -> None:
    plan = plan_for(fault)
    assert truth.problem(plan, recording([request(plan.target)] * 10), 10)


def test_faults_that_happened_count() -> None:
    def ok(fault: str, events: list[dict[str, JsonValue]], healthy: int = 3) -> bool:
        return truth.problem(plan_for(fault), recording(events, healthy), 10) is None

    def target(fault: str) -> str | None:
        return plan_for(fault).target

    assert ok("server_killed", [change(target("server_killed"), "unhealthy")])
    assert ok("slow_server", [request(target("slow_server"))] * 20)
    assert ok("http_500s", [request("s1", 500)] * 5)
    flaps = [change(target("flapping_health"), to) for to in ("unhealthy", "healthy")] * 2
    assert ok("flapping_health", flaps)
    assert ok("bad_weights", [request(target("bad_weights"), ms=5000)])
    added: dict[str, JsonValue] = {"event": "server_added"}
    limit = plan_for("traffic_spike").max_servers
    assert ok("traffic_spike", [added], limit - 1)
    assert not ok("traffic_spike", [added], limit)
    assert ok("autoscaler_at_max", [*[added] * 5, {"event": "scale_blocked"}])
    assert ok("healthy", [request("s1"), request("s2", 404)])
    assert not ok("healthy", [request("s1", 502)])
    assert not ok("healthy", [change("s1", "unhealthy")])


def test_incomplete_log_does_not_count() -> None:
    item = recording([request("s1")] * 10, counted=16)
    assert truth.missing_lines(item) == 6
    assert "differ by 6" in str(truth.problem(plan_for("healthy"), item, 10))
