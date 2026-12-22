"""The incident file: everything known about one time window, in one file.

It is gzip-compressed JSON. Its name is a random ID, so that neither the name nor
the content says what went wrong.
"""

import gzip
import io
import secrets
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    ValidationError,
    model_validator,
)

SUFFIX = ".json.gz"
MAX_BYTES = 200_000_000  # after decompression; a tiny gzip file can expand enormously


class IncidentError(Exception):
    """An incident file cannot be used."""


class _Model(BaseModel):
    # An unknown field is an error, so nothing extra, such as a label, can slip in.
    model_config = ConfigDict(extra="forbid", frozen=True)


class LogLine(_Model):
    """One log line. The ID is what a diagnosis cites as evidence."""

    id: Annotated[str, Field(pattern=r"^L[1-9][0-9]*$")]
    time: AwareDatetime
    data: dict[str, JsonValue]


class MetricSample(_Model):
    """All metrics at one moment, or the reason why they could not be read."""

    time: AwareDatetime
    values: dict[str, FiniteFloat] = {}
    error: str | None = None


class Incident(_Model):
    format_version: Literal[1] = 1
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    start: AwareDatetime
    end: AwareDatetime
    config: dict[str, JsonValue]
    logs: list[LogLine]
    metrics: list[MetricSample]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start must be before end")
        for number, line in enumerate(self.logs, start=1):
            if line.id != f"L{number}":
                raise ValueError(f"log line {number} has the ID {line.id}")
        times = [line.time for line in self.logs] + [sample.time for sample in self.metrics]
        for time in times:
            if not self.start <= time <= self.end:
                raise ValueError(f"{time.isoformat()} is outside the time window")
        return self


def new_id() -> str:
    return secrets.token_hex(8)


def save(incident: Incident, folder: Path) -> Path:
    """Write the incident to folder and return its path. Never overwrites a file."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (incident.id + SUFFIX)
    # mtime=0: the same incident always gives the same bytes.
    data = gzip.compress(incident.model_dump_json().encode(), mtime=0)
    with path.open("xb") as f:
        f.write(data)
    return path


def load(path: Path) -> Incident:
    """Read and check an incident file. It may come from anyone, so trust nothing."""
    try:
        with gzip.open(io.BytesIO(path.read_bytes())) as f:
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise IncidentError(f"{path.name}: larger than {MAX_BYTES} bytes")
        incident = Incident.model_validate_json(data)
    except (OSError, EOFError, ValidationError) as err:
        raise IncidentError(f"{path.name}: {err}") from err
    if path.name != incident.id + SUFFIX:
        raise IncidentError(f"{path.name}: the file name does not match the ID {incident.id}")
    return incident
