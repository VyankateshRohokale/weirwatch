"""Records a running Loadweir for a while and returns an incident.

The recorder only reads: the config file, the log file and /metrics. It never sees
which fault was injected, so it cannot give the answer away.
"""

import http.client
import json
import math
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import JsonValue

from weirwatch.incident import Incident, LogLine, MetricSample, new_id
from weirwatch.redact import redact_dict, redact_text

MAX_LINES = 200_000
_MAX_METRICS_BYTES = 5_000_000
_PREFIX = "loadweir_"  # the rest describes the Go program, not the traffic


class RecordError(Exception):
    """The recording cannot be made."""


@dataclass(frozen=True)
class Source:
    config: Path
    log: Path
    metrics_url: str

    def __post_init__(self) -> None:
        if not self.metrics_url.startswith(("http://", "https://")):
            raise RecordError("the metrics address must start with http:// or https://")


def record(
    source: Source,
    duration: float,
    every: float = 2,
    settle: float = 1,
    started: Callable[[], None] = lambda: None,
) -> Incident:
    """Watch Loadweir for duration seconds. Metrics are read every few seconds.

    Loadweir writes its log in the background, so settle is how long to wait for the
    last lines before reading them. It calls started when the window has begun.
    """
    if duration <= 0 or every <= 0:
        raise RecordError("the duration and the interval must be above 0")
    config = read_config(source.config)
    tail = LogTail(source.log)

    start = datetime.now(UTC)
    began = time.monotonic()
    metrics = []
    started()
    # 1e-9 because 0.3 / 0.1 is 2.9999999999999996
    for number in range(math.floor(duration / every + 1e-9) + 1):
        # Count from the beginning, so that slow answers do not add up to a delay.
        time.sleep(max(0, began + number * every - time.monotonic()))
        metrics.append(read_metrics(source.metrics_url))
    time.sleep(max(0, began + duration - time.monotonic()))
    end = datetime.now(UTC)

    time.sleep(settle)
    if all(sample.error for sample in metrics):
        raise RecordError(f"no metrics could be read: {metrics[0].error}")
    return Incident(
        id=new_id(),
        start=start,
        end=end,
        config=config,
        logs=tail.read(start, end),
        metrics=metrics,
    )


def read_config(path: Path) -> dict[str, JsonValue]:
    """Read the YAML config without secrets, comments and fault injection settings."""
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise RecordError(f"cannot read the config: {err}") from err
    if not isinstance(config, dict):
        raise RecordError("the config is not a list of settings")
    config.pop("faults", None)  # it would tell the investigator that this is a test
    # Through JSON, so that dates and number keys become plain text as well.
    return redact_dict(json.loads(json.dumps(config, default=str)))


def read_metrics(url: str) -> MetricSample:
    """Read /metrics once. A failure is part of the incident, so it is kept."""
    now = datetime.now(UTC)
    try:
        with urllib.request.urlopen(url, timeout=1.5) as response:  # noqa: S310 (checked in Source)
            text = response.read(_MAX_METRICS_BYTES).decode()
        return MetricSample(time=now, values=parse_metrics(text))
    except urllib.error.HTTPError as err:
        err.close()  # it holds the connection
        return MetricSample(time=now, error=f"HTTP status {err.code}")
    except (OSError, ValueError, http.client.HTTPException) as err:  # OSError includes timeouts
        return MetricSample(time=now, error=redact_text(str(err)))


def parse_metrics(text: str) -> dict[str, float]:
    """Parse the Prometheus text format, one 'name{labels} value' per line."""
    values = {}
    for line in text.splitlines():
        if not line.startswith(_PREFIX):
            continue
        series, _, number = line.rpartition(" ")  # a label may contain spaces
        value = float(number)
        if math.isfinite(value):  # JSON has no NaN
            values[redact_text(series)] = value
    return values


class LogTail:
    """Reads what is added to a log file after this object was created."""

    def __init__(self, path: Path) -> None:
        self._path = path
        try:
            with path.open("rb") as f:
                self._offset = f.seek(0, 2)
        except OSError as err:
            raise RecordError(f"cannot read the log: {err}") from err

    def read(self, start: datetime, end: datetime) -> list[LogLine]:
        """Return the lines from start to end."""
        lines: list[LogLine] = []
        events = 0
        now = None  # the time of the last line that had one
        for text in self._new_lines():
            data = _parse_object(text)
            if data is None:
                # Not JSON, such as a crash report. It belongs to the line before it.
                data = {"text": text}
            else:
                now = _parse_time(data.pop("time", None)) or now
                events += "event" in data
            if now is None or not start <= now <= end:
                continue
            if len(lines) == MAX_LINES:
                raise RecordError(f"more than {MAX_LINES} log lines; record a shorter time")
            lines.append(LogLine(id=f"L{len(lines) + 1}", time=now, data=redact_dict(data)))
        if lines and not events:
            raise RecordError("no line has an event name, so this is not Loadweir's log")
        return lines

    def _new_lines(self) -> Iterator[str]:
        with self._path.open("rb") as f:
            if f.seek(0, 2) < self._offset:
                raise RecordError("the log file became shorter while recording")
            f.seek(max(0, self._offset - 1))
            if self._offset > 0:
                f.readline()  # the rest of a line that was half written at the start
            for line in f:
                if text := line.decode(errors="replace").strip():
                    yield text


def _parse_object(text: str) -> dict[str, JsonValue] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _parse_time(value: JsonValue) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed if parsed and parsed.tzinfo else None
