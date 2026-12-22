"""Finds the cause with fixed rules and no AI.

The rules are checked from the most specific sign to the least specific one, because
one fault causes others: a killed server also makes the autoscaler add one.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median

from weirwatch.diagnosis import (
    Cause,
    Diagnosis,
    Evidence,
    LogEvidence,
    MetricEvidence,
    metric_value,
)
from weirwatch.incident import Incident, LogLine

EDGE = 8  # seconds at the start and at the end that are compared
LATE = 20  # seconds at the end in which latencies are compared
MIN_REFUSED = 3
MIN_FLAPS = 2
MIN_ERRORS = 5
MIN_GROWTH = 2  # times more traffic
MIN_SLOWDOWN = 3  # times slower than the fastest server

FIXES: dict[Cause, str] = {
    "server_killed": "Restart {server} and find out why it stopped.",
    "slow_server": "Take {server} out of rotation and look for what slows it down.",
    "http_500s": "Read the application log of {server}, or roll back its last change.",
    "flapping_health": "Check why the health check of {server} fails while other answers are fine.",
    "bad_weights": "Lower the weight of {server} to match what it can handle.",
    "traffic_spike": "Nothing urgent: the autoscaler has room. Check if the traffic is expected.",
    "autoscaler_at_max": "Raise autoscale.max, or limit the traffic.",
    "no_incident": "Nothing to do.",
    "unknown": "Look at the incident by hand.",
}


@dataclass
class _Facts:
    """What the rules need to know, collected in one pass over the log."""

    incident: Incident
    length: float = 0
    refused: defaultdict[str, list[LogLine]] = field(default_factory=lambda: defaultdict(list))
    failed_checks: defaultdict[str, list[LogLine]] = field(
        default_factory=lambda: defaultdict(list)
    )
    errors: defaultdict[str, list[LogLine]] = field(default_factory=lambda: defaultdict(list))
    events: defaultdict[str, list[LogLine]] = field(default_factory=lambda: defaultdict(list))
    early: defaultdict[str, list[LogLine]] = field(default_factory=lambda: defaultdict(list))
    late: defaultdict[str, list[LogLine]] = field(default_factory=lambda: defaultdict(list))
    requests: Counter[str] = field(default_factory=Counter)  # "start" and "end"
    trouble: list[LogLine] = field(default_factory=list)


def diagnose(incident: Incident) -> Diagnosis:
    facts = _collect(incident)
    for rule in (_killed, _flapping, _errors, _traffic, _slow):
        if result := rule(facts):
            return result
    if facts.trouble:
        return _answer(
            "unknown", None, _some(facts.trouble), "Something failed, but no rule matches.", "low"
        )
    return _answer(
        "no_incident", None, [], "No failures, slow servers or large changes in traffic."
    )


def _collect(incident: Incident) -> _Facts:
    facts = _Facts(incident, (incident.end - incident.start).total_seconds())
    for line in incident.logs:
        data, event = line.data, str(line.data.get("event"))
        server = str(data.get("server_id") or data.get("from_server") or "")
        second = (line.time - incident.start).total_seconds()
        facts.events[event].append(line)
        if "connection refused" in str(data.get("error")):
            facts.refused[server].append(line)
        if event == "health_changed" and data.get("to") == "unhealthy":
            facts.trouble.append(line)
            if data.get("source") == "active":  # by a health check, not by failed requests
                facts.failed_checks[server].append(line)
        if event != "request_completed":
            continue
        status = data.get("status")
        if isinstance(status, int) and status >= 500:
            facts.trouble.append(line)
            if status == 500:  # 502 to 504 come from Loadweir itself
                facts.errors[server].append(line)
        timed = server and isinstance(data.get("server_ms"), int | float)
        if second < EDGE:
            facts.requests["start"] += 1
            if timed:
                facts.early[server].append(line)
        if second >= facts.length - EDGE:
            facts.requests["end"] += 1
        if timed and second >= facts.length - LATE:
            facts.late[server].append(line)
    return facts


def _answer(
    cause: Cause,
    server: str | None,
    evidence: list[Evidence],
    explanation: str,
    confidence: str = "high",
) -> Diagnosis:
    return Diagnosis.model_validate(
        {
            "cause": cause,
            "affected_server": server,
            "confidence": confidence,
            "evidence": evidence,
            # Cut off, because a server name from the log could be very long.
            "explanation": explanation[:2_000],
            "suggested_fix": FIXES[cause].format(server=server)[:2_000],
        }
    )


def _most(found: dict[str, list[LogLine]], least: int) -> tuple[str, list[LogLine]] | None:
    """Return the server with the most lines, if there are at least that many."""
    server, lines = max(found.items(), key=lambda item: len(item[1]), default=("", []))
    return (server, lines) if len(lines) >= least else None


def _some(lines: list[LogLine]) -> list[Evidence]:
    return [LogEvidence(id=line.id) for line in lines[:3]]


def _killed(facts: _Facts) -> Diagnosis | None:
    if not (found := _most(facts.refused, MIN_REFUSED)):
        return None
    server, lines = found
    text = f"{server} refused {len(lines)} connections, so nothing listens there any more."
    return _answer("server_killed", server, _some(lines), text)


def _flapping(facts: _Facts) -> Diagnosis | None:
    if not (found := _most(facts.failed_checks, MIN_FLAPS)):
        return None
    server, lines = found
    text = f"Health checks made {server} unhealthy {len(lines)} times, and it came back in between."
    return _answer("flapping_health", server, _some(lines), text)


def _errors(facts: _Facts) -> Diagnosis | None:
    if not (found := _most(facts.errors, MIN_ERRORS)):
        return None
    server, lines = found
    total = sum(len(others) for others in facts.errors.values())
    if len(lines) < 0.8 * total:
        return None  # many servers have errors, so it is not about one of them
    text = f"{server} sent {len(lines)} of the {total} answers with status 500."
    return _answer("http_500s", server, _some(lines), text)


def _traffic(facts: _Facts) -> Diagnosis | None:
    start, end = facts.requests["start"], facts.requests["end"]
    if end < MIN_GROWTH * max(start, 1):
        return None
    text = f"Traffic grew from {start} to {end} requests in {EDGE} seconds."
    blocked, added = facts.events["scale_blocked"], facts.events["server_added"]
    if blocked:
        text += " The autoscaler wanted more servers but is at its maximum."
        return _answer("autoscaler_at_max", None, _some(blocked), text)
    if added:
        text += f" The autoscaler added {len(added)} servers and still has room."
        evidence = _some(added)
        for begin, stop in ((0.0, float(EDGE)), (facts.length - EDGE, facts.length)):
            series = 'loadweir_requests_total{code="200"}'
            value = metric_value(facts.incident, series, "increase", begin, stop)
            if value is not None:
                evidence.append(
                    MetricEvidence(
                        series=series,
                        stat="increase",
                        from_second=begin,
                        to_second=stop,
                        value=value,
                    )
                )
        return _answer("traffic_spike", None, evidence, text)
    return None


def _latency(lines: list[LogLine]) -> float:
    # server_ms is 0 if the server never answered. Then the client's waiting time counts.
    times = [line.data.get("server_ms") or line.data.get("duration_ms") or 0 for line in lines]
    return median(time if isinstance(time, int | float) else 0 for time in times)


def _slow(facts: _Facts) -> Diagnosis | None:
    late = {server: _latency(lines) for server, lines in facts.late.items() if len(lines) >= 5}
    if len(late) < 2:
        return None
    server = max(late, key=lambda name: late[name])
    fastest = max(1, min(late.values()))
    if late[server] < MIN_SLOWDOWN * fastest:
        return None
    slowest = sorted(facts.late[server], key=lambda line: -_latency([line]))
    text = (
        f"Half of the answers of {server} take over {late[server]:.0f} ms, others {fastest:.0f} ms."
    )

    was_slow = server in facts.early and _latency(facts.early[server]) >= MIN_SLOWDOWN * fastest
    if was_slow and _has_top_weight(facts.incident, server):
        text += " It was slow from the start and has the highest weight."
        return _answer("bad_weights", server, _some(slowest), text, "medium")
    return _answer("slow_server", server, _some(slowest), text)


def _has_top_weight(incident: Incident, server: str) -> bool:
    backends = incident.config.get("backends")
    if not isinstance(backends, list):
        return False
    weights = {
        str(backend.get("id")): weight
        for backend in backends
        if isinstance(backend, dict) and isinstance(weight := backend.get("weight", 1), int)
    }
    return len(set(weights.values())) > 1 and weights.get(server) == max(weights.values())
