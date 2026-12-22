"""Checks that a recording is complete and shows the planned fault, by evals/README.md."""

from collections import Counter

from lab.plan import Plan
from weirwatch.incident import Incident

MAX_MISSING = 5  # requests that end while the metrics are being read may count on either side


def missing_lines(item: Incident) -> float:
    """Compare the log with the request counter in the metrics. 0 means they agree."""
    if any(sample.error for sample in item.metrics):
        return float("inf")
    first, last = item.metrics[0], item.metrics[-1]
    counted = sum(
        value - first.values.get(name, 0)
        for name, value in last.values.items()
        if name.startswith("loadweir_requests_total{")
    )
    logged = sum(
        line.data.get("event") == "request_completed" and first.time < line.time <= last.time
        for line in item.logs
    )
    return abs(counted - logged)


def problem(plan: Plan, item: Incident, injected: float) -> str | None:
    """Return why the recording does not match its label, or None if it does.

    injected is when the fault started, in seconds from the start of the window.
    """
    changes: Counter[tuple[str, str]] = Counter()
    later_answers: list[float] = []  # of the target, in ms
    statuses: Counter[int] = Counter()
    events: Counter[str] = Counter()
    for line in item.logs:
        data = line.data
        event = str(data.get("event"))
        events[event] += 1
        if event == "health_changed":
            changes[str(data["server_id"]), str(data["to"])] += 1
        elif event == "request_completed":
            status = data["status"]
            assert isinstance(status, int)
            statuses[status] += 1
            after = (line.time - item.start).total_seconds() >= injected
            took = data["server_ms"]
            assert isinstance(took, int | float)
            if after and data["server_id"] == plan.target:
                later_answers.append(took)

    target = plan.target or ""
    if (missing := missing_lines(item)) > MAX_MISSING:
        return f"log and metrics differ by {missing} requests"
    healthy = item.metrics[-1].values.get('loadweir_servers{state="healthy"}', 0)
    match plan.fault:
        case "server_killed":
            ok = changes[target, "unhealthy"] >= 1
        case "slow_server":
            ok = len(later_answers) >= 20
        case "http_500s":
            ok = statuses[500] >= 5
        case "flapping_health":
            ok = changes[target, "unhealthy"] + changes[target, "healthy"] >= 4
        case "bad_weights":
            mean = sum(later_answers) / max(1, len(later_answers))
            ok = mean > 3 * plan.service_time * 1000
        case "traffic_spike":
            ok = events["server_added"] >= 1 and healthy < plan.max_servers
        case "autoscaler_at_max":
            started = plan.servers + events["server_added"]
            ok = started >= plan.max_servers and events["scale_blocked"] >= 1
        case "healthy":
            errors = sum(count for status, count in statuses.items() if status >= 500)
            ok = errors == 0 and not any(to == "unhealthy" for _, to in changes)
        case _:
            raise ValueError(plan.fault)
    if ok:
        return None
    return f"events {dict(events)}, statuses {dict(statuses)}, changes {dict(changes)}"
