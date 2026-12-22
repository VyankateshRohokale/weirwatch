"""The answer that every approach gives, and the check of its evidence."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from weirwatch.incident import Incident, LogLine

Cause = Literal[
    "server_killed",
    "slow_server",
    "http_500s",
    "flapping_health",
    "bad_weights",
    "traffic_spike",
    "autoscaler_at_max",
    "no_incident",
    "unknown",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LogEvidence(_Model):
    """Points to one log line."""

    kind: Literal["log"] = "log"
    id: str


class MetricEvidence(_Model):
    """States a number that can be calculated again from the metric samples."""

    kind: Literal["metric"] = "metric"
    series: str
    stat: Literal["first", "last", "min", "max", "increase"]
    from_second: Annotated[float, Field(ge=0)]
    to_second: float
    value: FiniteFloat


Evidence = Annotated[LogEvidence | MetricEvidence, Field(discriminator="kind")]


class Diagnosis(_Model):
    cause: Cause
    affected_server: str | None
    confidence: Literal["low", "medium", "high"]
    evidence: Annotated[list[Evidence], Field(max_length=20)]
    explanation: Annotated[str, Field(max_length=2_000)]
    suggested_fix: Annotated[str, Field(max_length=2_000)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.cause in ("no_incident", "unknown"):
            if self.affected_server is not None:
                raise ValueError(f"{self.cause} cannot have an affected server")
        elif not self.evidence:
            raise ValueError("a cause needs evidence")
        return self


def invalid_evidence(diagnosis: Diagnosis, incident: Incident) -> list[str]:
    """Return what is wrong with the evidence.

    An empty list means that the evidence is real, not that it proves the cause.
    """
    found = (evidence_problem(item, incident) for item in diagnosis.evidence)
    return [problem for problem in found if problem]


def evidence_problem(item: Evidence, incident: Incident) -> str | None:
    if isinstance(item, LogEvidence):
        return None if log_line(incident, item.id) else f"there is no log line {item.id}"
    actual = metric_value(incident, item.series, item.stat, item.from_second, item.to_second)
    if actual is None:
        return f"{item.series} has no values in that time"
    if abs(actual - item.value) > max(0.01, 0.01 * abs(actual)):  # allows for rounding
        return f"{item.stat} of {item.series} is {actual:g}, not {item.value:g}"
    return None


def log_line(incident: Incident, line_id: str) -> LogLine | None:
    """Line n has the ID Ln. Incident checks that."""
    number = line_id.removeprefix("L")
    if not (number.isascii() and number.isdecimal() and len(number) < 10):
        return None
    index = int(number) - 1
    found = incident.logs[index] if 0 <= index < len(incident.logs) else None
    return found if found and found.id == line_id else None


def metric_value(
    incident: Incident, series: str, stat: str, from_second: float, to_second: float
) -> float | None:
    """Calculate one number from the samples in a part of the window."""
    values = [
        sample.values[series]
        for sample in incident.metrics
        if from_second <= (sample.time - incident.start).total_seconds() <= to_second
        and series in sample.values
    ]
    if not values:
        return None
    match stat:
        case "first":
            return values[0]
        case "last":
            return values[-1]
        case "min":
            return min(values)
        case "max":
            return max(values)
        case "increase":  # counters only go up while Loadweir runs
            return values[-1] - values[0]
    raise ValueError(f"unknown stat {stat}")
