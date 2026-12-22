from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from weirwatch.incident import Incident, LogLine, MetricSample, new_id

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
Event = tuple[float, dict[str, JsonValue]]


def build(
    events: list[Event],
    metrics: dict[str, list[float]] | None = None,
    config: dict[str, JsonValue] | None = None,
) -> Incident:
    """Make a 45 s incident from (second, data) pairs and one metric value every 2 s."""
    metrics = metrics or {}
    return Incident(
        id=new_id(),
        start=START,
        end=START + timedelta(seconds=45),
        config=config or {},
        logs=[
            LogLine(id=f"L{number}", time=START + timedelta(seconds=second), data=data)
            for number, (second, data) in enumerate(sorted(events, key=lambda e: e[0]), start=1)
        ],
        metrics=[
            MetricSample(
                time=START + timedelta(seconds=2 * number),
                values={name: values[number] for name, values in metrics.items()},
            )
            for number in range(max((len(values) for values in metrics.values()), default=0))
        ],
    )


def requests(server: str, ms: float, begin: int = 0, stop: int = 45, rate: int = 2) -> list[Event]:
    data: dict[str, JsonValue] = {
        "event": "request_completed",
        "server_id": server,
        "status": 200,
        "server_ms": ms,
    }
    return [(begin + n / rate, data) for n in range((stop - begin) * rate)]
