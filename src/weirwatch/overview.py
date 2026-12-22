"""Describes an incident in a few thousand tokens, because a whole one can have a million.

It only counts, groups and samples. It does not judge: no line says that something is
wrong, slow or a cause.
"""

import json
import re
from collections import Counter, defaultdict
from statistics import median

from weirwatch.incident import Incident, LogLine
from weirwatch.redact import redact_dict

PERIOD = 5  # seconds in one column
MAX_SERVERS = 12
MAX_GROUPS = 40
MAX_SERIES = 40
MAX_NAME = 160
MAX_CONFIG = 3_000
EXAMPLES = 3
_DETAILS = ("server_id", "from_server", "to", "source", "error", "reason")


def overview(incident: Incident) -> str:
    logs = [line.model_copy(update={"data": redact_dict(line.data)}) for line in incident.logs]
    length = (incident.end - incident.start).total_seconds()
    parts = [
        f"Window: second 0 to {length:.0f}. {len(logs)} log lines.",
        "Config: " + _json(redact_dict(incident.config))[:MAX_CONFIG],
        *_requests(incident, [x for x in logs if x.data.get("event") == "request_completed"]),
        *_events(incident, [x for x in logs if x.data.get("event") != "request_completed"]),
        *_metrics(incident),
    ]
    return "\n".join(parts)


def _quote(value: object) -> str:
    """JSON keeps text from the log on one line, so that it cannot pose as a new section."""
    return _json(value)[:MAX_NAME]


def _json(value: object) -> str:
    return json.dumps(value).replace("<", "\\u003c")  # so that it cannot close the data block


def _second(incident: Incident, line: LogLine) -> float:
    return (line.time - incident.start).total_seconds()


def _requests(incident: Incident, lines: list[LogLine]) -> list[str]:
    length = (incident.end - incident.start).total_seconds()
    columns = max(1, min(60, round(length / PERIOD)))
    cells: dict[str, list[list[float]]] = defaultdict(lambda: [[] for _ in range(columns)])
    slowest: dict[str, tuple[float, str]] = {}
    failed: dict[tuple[str, str, str], list[LogLine]] = defaultdict(list)
    for line in lines:
        data = line.data
        server = _quote(data.get("server_id"))
        time = data.get("server_ms")
        ms = float(time) if isinstance(time, int | float) else 0.0
        cells[server][min(columns - 1, int(_second(incident, line) // PERIOD))].append(ms)
        if ms > slowest.get(server, (0, ""))[0]:
            slowest[server] = (ms, line.id)
        status = data.get("status")
        if not isinstance(status, int) or status >= 400:
            aborted = _quote(data.get("aborted_by"))
            failed[_quote(status), server, aborted].append(line)

    result = [
        f"\nRequests per server in steps of {PERIOD} s, as count/median server_ms "
        "(+n: n more requests that the server never answered):"
    ]
    for server in sorted(cells)[:MAX_SERVERS]:
        row = []
        for times in cells[server]:
            answered = [ms for ms in times if ms > 0]
            cell = f"{len(answered)}/{median(answered):.0f}" if answered else "0"
            missing = len(times) - len(answered)
            row.append(cell + (f"+{missing}" if missing else ""))
        result.append(f"{server}: {' '.join(row)}")
    result += _left_out(len(cells) - MAX_SERVERS, "servers")
    result.append("\nSlowest answer per server:")
    result += [
        f"{s}: {ms:.0f} ms ({id_})" for s, (ms, id_) in sorted(slowest.items())[:MAX_SERVERS]
    ]
    result.append(
        "\nAnswers with status 400 or higher:" if failed else "\nNo status 400 or higher."
    )
    groups = sorted(failed.items(), key=lambda item: -len(item[1]))
    for (status, server, aborted), found in groups[:MAX_GROUPS]:
        name = f"status {status}, server {server}, aborted_by {aborted}"
        result.append(f"{name}: {_when(incident, found)}")
    return result + _left_out(len(groups) - MAX_GROUPS, "groups")


def _events(incident: Incident, lines: list[LogLine]) -> list[str]:
    groups: dict[str, list[LogLine]] = defaultdict(list)
    for line in lines:
        details = {name: line.data[name] for name in _DETAILS if name in line.data}
        # Every connection has another port. Without it, equal errors form one group.
        text = " ".join(
            f"{name}={re.sub(r':[0-9]{2,5}', ':PORT', _quote(value))}"
            for name, value in details.items()
        )
        groups[f"{_quote(line.data.get('event', 'plain text'))} {text}"].append(line)
    result = ["\nOther events, in order of appearance:" if groups else "\nNo other events."]
    # Most frequent first when there is too much, so that a flood of rare lines hides nothing.
    kept = Counter({name: len(found) for name, found in groups.items()}).most_common(MAX_GROUPS)
    names = {name for name, _ in kept}
    result += [
        f"{name}: {_when(incident, found)}" for name, found in groups.items() if name in names
    ]
    return result + _left_out(len(groups) - MAX_GROUPS, "groups")


def _when(incident: Incident, lines: list[LogLine]) -> str:
    first, last = _second(incident, lines[0]), _second(incident, lines[-1])
    ids = ", ".join(line.id for line in lines[:EXAMPLES])
    return f"{len(lines)} times, second {first:.1f} to {last:.1f} ({ids})"


def _metrics(incident: Incident) -> list[str]:
    values: dict[str, list[float]] = defaultdict(list)
    for sample in incident.metrics:
        for name, value in sample.values.items():
            if not re.search(r"_(?:bucket|sum|count)(?:\{|$)", name):
                values[name].append(value)
    result = ["\nMetrics as first/max/last value in the window:"]
    for name in sorted(values)[:MAX_SERIES]:
        found = values[name]
        result.append(f"{_quote(name)}: {found[0]:g}/{max(found):g}/{found[-1]:g}")
    failed = sum(sample.error is not None for sample in incident.metrics)
    if failed:
        result.append(f"{failed} of {len(incident.metrics)} metric readings failed.")
    return result + _left_out(len(values) - MAX_SERIES, "series")


def _left_out(count: int, what: str) -> list[str]:
    return [f"({count} more {what} left out)"] if count > 0 else []
