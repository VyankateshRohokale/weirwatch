import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from weirwatch import incident
from weirwatch.incident import Incident, IncidentError, LogLine, MetricSample

START = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def example() -> Incident:
    return Incident(
        id=incident.new_id(),
        start=START,
        end=START + timedelta(seconds=60),
        config={"algorithm": "round_robin"},
        logs=[LogLine(id="L1", time=START, data={"event": "retry", "attempts": 2})],
        metrics=[
            MetricSample(time=START, values={"loadweir_retries_total": 1}),
            MetricSample(time=START, error="timed out"),
        ],
    )


def test_saving_and_loading_changes_nothing(tmp_path: Path) -> None:
    item = example()
    path = incident.save(item, tmp_path / "new")
    assert path.name == f"{item.id}.json.gz"
    assert incident.load(path) == item
    with pytest.raises(FileExistsError):
        incident.save(item, tmp_path / "new")


@pytest.mark.parametrize(
    "change",
    [
        {"format_version": 2},
        {"label": "server_killed"},
        {"end": START.isoformat()},
        {"start": "2026-12-22T12:00:00"},  # no time zone
        {"logs": [{"id": "L2", "time": START.isoformat(), "data": {}}]},
        {"metrics": [{"time": "2026-12-22T13:00:00Z", "values": {}}]},
    ],
)
def test_wrong_content_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    item = example()
    data = json.loads(item.model_dump_json()) | change
    path = tmp_path / f"{item.id}.json.gz"
    path.write_bytes(gzip.compress(json.dumps(data).encode()))
    with pytest.raises(IncidentError):
        incident.load(path)


def test_wrong_files_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = incident.save(example(), tmp_path)
    data = good.read_bytes()

    good.write_bytes(data[:-20])
    with pytest.raises(IncidentError):
        incident.load(good)
    good.write_bytes(b"not gzip")
    with pytest.raises(IncidentError):
        incident.load(good)

    renamed = tmp_path / "server-killed.json.gz"
    renamed.write_bytes(data)
    with pytest.raises(IncidentError, match="does not match"):
        incident.load(renamed)

    good.write_bytes(data)
    monkeypatch.setattr(incident, "MAX_BYTES", 100)
    with pytest.raises(IncidentError, match="larger than"):
        incident.load(good)
