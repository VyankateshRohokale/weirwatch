"""The tools of the investigator. They only read one incident that is already in memory.

No tool can open a file, use the network, start a program or change anything.
"""

from collections import Counter
from collections.abc import Callable
from statistics import median
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from weirwatch.diagnosis import metric_value
from weirwatch.incident import Incident, LogLine
from weirwatch.llm import Tool, plain_schema
from weirwatch.overview import quote, second, to_json
from weirwatch.redact import redact_dict, redact_text

MAX_RESULT = 2_000  # characters
MAX_LINE = 300
MAX_LINES = 15
MAX_POINTS = 30
MAX_NAMES = 40

Second = Annotated[float, Field(ge=0)]
Text = Annotated[str, Field(max_length=200)]


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Period(_Arguments):
    from_second: Second = 0
    to_second: Annotated[Second | None, Field(description="default: the end")] = None

    def has(self, at: float) -> bool:
        return self.from_second <= at and (self.to_second is None or at <= self.to_second)


class SearchLogs(_Period):
    event: Annotated[Text | None, Field(description="exact name, such as retry")] = None
    server: Annotated[Text | None, Field(description="server_id or from_server")] = None
    status: Annotated[int | None, Field(description="exact HTTP status")] = None
    contains: Annotated[Text | None, Field(description="text anywhere in the line")] = None
    sort: Literal["time", "slowest"] = "time"
    # Too many is no mistake worth a step. Groq would refuse it if the form had a maximum.
    limit: Annotated[
        int,
        Field(ge=1, description=f"at most {MAX_LINES}"),
        AfterValidator(lambda limit: min(limit, MAX_LINES)),
    ] = 8


class QueryMetric(_Period):
    series: Annotated[Text, Field(description="exact name, or a part of it to find names")]


class ListServers(_Period):
    pass


class ScalingEvents(_Arguments):
    pass


class Toolbox:
    def __init__(self, incident: Incident) -> None:
        self._incident = incident
        # Secrets go first, so that a search cannot find out whether a guess is right.
        self._logs = [
            line.model_copy(update={"data": redact_dict(line.data)}) for line in incident.logs
        ]
        self._config = redact_dict(incident.config)

    def run(self, name: str, arguments: str) -> tuple[str, str]:
        """Return the arguments as understood, and the result or what is wrong."""
        kind, _ = TOOLS[name]
        try:
            parsed = kind.model_validate_json(arguments or "{}")
        except ValidationError as err:
            problems = err.errors(include_url=False, include_input=False)
            text = "; ".join(f"{'.'.join(map(str, p['loc']))}: {p['msg']}" for p in problems)
            return "{}", f"Wrong arguments: {text}"[:MAX_RESULT]
        method: Callable[[Any], list[str]] = getattr(self, f"_{name}")
        lines, size = [], 0
        for line in method(parsed):
            size += len(line) + 1
            if size > MAX_RESULT:
                lines.append("(more left out, ask for less)")
                break
            lines.append(line)
        return redact_text(parsed.model_dump_json(exclude_defaults=True)), "\n".join(lines)

    def brief(self) -> str:
        """Say what there is to look at, without any finding."""
        length = (self._incident.end - self._incident.start).total_seconds()
        events = Counter(quote(line.data.get("event", "plain text")) for line in self._logs)
        counted = ", ".join(f"{name[:60]} {count}" for name, count in events.most_common(20))
        return (
            f"Window: second 0 to {length:.0f}.\nConfig: {to_json(self._config)[:2_000]}\n"
            f"Log lines per event: {counted or 'none'}\n"
            f"Metric samples: {len(self._incident.metrics)}"
        )

    def _within(self, period: _Period) -> list[tuple[float, LogLine]]:
        timed = ((second(self._incident, line), line) for line in self._logs)
        return [(at, x) for at, x in timed if period.has(at)]

    def _search_logs(self, args: SearchLogs) -> list[str]:
        def matches(line: LogLine) -> bool:
            data = line.data
            return (
                (args.event is None or data.get("event") == args.event)
                and (
                    args.server is None
                    or args.server in (data.get("server_id"), data.get("from_server"))
                )
                and (args.status is None or data.get("status") == args.status)
                and (args.contains is None or args.contains.lower() in to_json(data).lower())
            )

        found = [(at, line) for at, line in self._within(args) if matches(line)]
        if args.sort == "slowest":
            found.sort(key=lambda item: -_number(item[1], "duration_ms"))
        lines = [f"{len(found)} lines match. Showing {min(len(found), args.limit)}:"]
        lines += [_show(at, line) for at, line in found[: args.limit]]
        return lines

    def _query_metric(self, args: QueryMetric) -> list[str]:
        names = {name for sample in self._incident.metrics for name in sample.values}
        if args.series not in names:
            near = sorted(name for name in names if args.series.lower() in name.lower())
            some = near[:MAX_NAMES]
            return [
                f"No series has this exact name. {len(near)} contain it:",
                *[quote(name) for name in some],
            ]
        points = []
        for sample in self._incident.metrics:
            at = (sample.time - self._incident.start).total_seconds()
            if args.has(at) and args.series in sample.values:
                points.append((at, sample.values[args.series]))
        if not points:
            return ["No values in this period."]
        end = args.to_second if args.to_second is not None else points[-1][0]
        stats = {
            stat: metric_value(self._incident, args.series, stat, args.from_second, end)
            for stat in ("first", "last", "min", "max", "increase")
        }
        step = -(-len(points) // MAX_POINTS)
        shown = " ".join(f"{at:.0f}:{value:.6g}" for at, value in points[::step])
        return [", ".join(f"{k} {v:.6g}" for k, v in stats.items() if v is not None), shown]

    def _list_servers(self, args: ListServers) -> list[str]:
        weights: dict[str, Any] = {}
        backends = self._config.get("backends")
        for backend in backends if isinstance(backends, list) else []:
            if isinstance(backend, dict):
                weights[str(backend.get("id"))] = backend.get("weight", 1)
        requests: dict[str, list[LogLine]] = {}
        failed: Counter[str] = Counter()
        for _, line in self._within(args):
            if line.data.get("event") == "request_completed" and line.data.get("server_id"):
                requests.setdefault(str(line.data["server_id"]), []).append(line)
            elif line.data.get("event") == "retry":
                failed[str(line.data.get("from_server"))] += 1
        result = ["Final attempts of requests in this period:"]
        for server in sorted({*weights, *requests, *failed}):
            lines = requests.get(server, [])
            times = [ms for line in lines if (ms := _number(line, "server_ms")) > 0]
            status = Counter(quote(line.data.get("status")) for line in lines)
            text = f"{quote(server)}: {len(lines)} requests"
            if server in weights:
                text += f", weight {quote(weights[server])}"
            if times:
                text += f", server_ms median {median(times):.0f} max {max(times):.0f}"
            if len(times) < len(lines):
                text += f", {len(lines) - len(times)} never answered"
            if status:
                text += ", status " + " ".join(f"{k}:{n}" for k, n in status.most_common(5))
            result.append(text + f", {failed[server]} attempts moved to another server")
        return result

    def _scaling_events(self, _: ScalingEvents) -> list[str]:
        names = ("scale_", "server_added", "server_removed", "drain_")
        found = [
            _show(second(self._incident, line), line)
            for line in self._logs
            if str(line.data.get("event")).startswith(names)
        ]
        settings = to_json(self._config.get("autoscale", "not configured"))[:600]
        return [f"autoscale settings: {settings}", *(found or ["No scaling events."])]


def _number(line: LogLine, name: str) -> float:
    value = line.data.get(name)
    return float(value) if isinstance(value, int | float) else 0.0


def _show(at: float, line: LogLine) -> str:
    # Escaped JSON on one line, so that text from the log cannot pose as anything else.
    data = {name: value for name, value in line.data.items() if name not in ("level", "time")}
    return f"{line.id} second {at:.1f} {to_json(data)[:MAX_LINE]}"


TOOLS: dict[str, tuple[type[_Arguments], str]] = {
    "search_logs": (SearchLogs, "Find log lines. All filters must match."),
    "query_metric": (QueryMetric, "Get the values of one metric series as second:value."),
    "list_servers": (
        ListServers,
        "Compare all servers in a period: requests, latency, status codes, weights.",
    ),
    "scaling_events": (ScalingEvents, "Get the autoscaler settings and everything it did."),
}


def descriptions() -> list[Tool]:
    return [
        {
            "type": "function",
            "function": {"name": name, "description": text, "parameters": plain_schema(kind)},
        }
        for name, (kind, text) in TOOLS.items()
    ]
