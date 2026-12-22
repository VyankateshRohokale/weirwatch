import gzip
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from weirwatch import cli, incident, recorder
from weirwatch.recorder import LogTail, RecordError, Source, parse_metrics, read_config, record

METRICS = """\
# HELP loadweir_requests_total Requests.
# TYPE loadweir_requests_total counter
loadweir_requests_total{code="200"} 8
loadweir_server_in_flight{server="a b"} 1e+06
loadweir_x NaN
go_goroutines 18
"""
CONFIG = """\
algorithm: round_robin # COMMENT: s1 is broken on purpose
backends:
  - {id: s1, url: "http://bob:hunter2@127.0.0.1:9001", weight: 3}
api_token: hunter2
faults:
  listen: 127.0.0.1:8081
"""


class FakeLoadweir:
    """Serves /metrics, and writes a log line each time they are read."""

    def __init__(self, folder: Path) -> None:
        self.log = folder / "lw.log"
        self.log.write_text('{"time":"2026-12-22T10:00:00Z","event":"old"}\n')
        self.config = folder / "lw.yaml"
        self.config.write_text(CONFIG)
        self.broken = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                fake.write(event="retry", path="/x?token=hunter2")
                self.send_response(500 if fake.broken else 200)
                self.end_headers()
                self.wfile.write(METRICS.encode())

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/metrics"

    def write(self, **data: Any) -> None:
        with self.log.open("a") as f:
            f.write(json.dumps({"time": datetime.now(UTC).isoformat(), **data}) + "\n")

    @property
    def source(self) -> Source:
        return Source(self.config, self.log, self.url)


@pytest.fixture
def fake(tmp_path: Path) -> Iterator[FakeLoadweir]:
    fake = FakeLoadweir(tmp_path)
    thread = threading.Thread(target=fake.server.serve_forever, args=(0.01,))
    thread.start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
    thread.join()


def test_records_a_window_without_secrets(fake: FakeLoadweir, tmp_path: Path) -> None:
    item = record(fake.source, duration=0.4, every=0.1, settle=0)
    assert len(item.metrics) == 5
    assert item.metrics[0].values == {
        'loadweir_requests_total{code="200"}': 8,
        'loadweir_server_in_flight{server="a b"}': 1e6,
    }
    assert [line.data["event"] for line in item.logs] == ["retry"] * 5
    assert item.logs[4].id == "L5"

    content = gzip.decompress(incident.save(item, tmp_path).read_bytes()).decode()
    for hidden in ("hunter2", "bob", "faults", "8081", "COMMENT", str(tmp_path)):
        assert hidden not in content


def test_metric_gaps_are_kept(fake: FakeLoadweir) -> None:
    timer = threading.Timer(0.15, setattr, (fake, "broken", True))
    timer.start()
    item = record(fake.source, duration=0.3, every=0.1, settle=0)
    timer.join()
    assert [sample.error is None for sample in item.metrics] == [True, True, False, False]
    assert "500" in str(item.metrics[3].error)


def test_no_metrics_at_all_is_an_error(fake: FakeLoadweir) -> None:
    fake.broken = True
    with pytest.raises(RecordError, match="no metrics"):
        record(fake.source, duration=0.1, every=0.1, settle=0)


def test_log_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    end = start + timedelta(seconds=10)
    log = tmp_path / "log"
    log.write_text('{"time":"2026-12-22T12:00:01Z","event":"half wri')
    tail = LogTail(log)
    with log.open("a") as f:
        f.write(
            'tten"}\n'
            "text before any time\n"
            '{"time":"2026-12-22T11:59:59.999999999Z","event":"early"}\n'
            '{"time":"2026-12-22T12:00:00.123456789Z","event":"a","n":1}\n'
            "panic: password=hunter2\n"
            '{"time":"nonsense","event":"b"}\n'
            "\n"
            '{"time":"2026-12-22T12:00:10.1Z","event":"late"}\n'
        )
    lines = tail.read(start, end)
    assert [(line.id, line.data) for line in lines] == [
        ("L1", {"event": "a", "n": 1}),
        ("L2", {"text": "panic: password=[REDACTED]"}),
        ("L3", {"event": "b"}),
    ]

    monkeypatch.setattr(recorder, "MAX_LINES", 2)
    with pytest.raises(RecordError, match="shorter time"):
        tail.read(start, end)
    log.write_text("")
    with pytest.raises(RecordError, match="became shorter"):
        tail.read(start, end)


def test_list_of_injected_faults_is_refused(tmp_path: Path) -> None:
    faults = tmp_path / "faults.jsonl"
    faults.touch()
    tail = LogTail(faults)
    now = datetime.now(UTC)
    faults.write_text(json.dumps({"time": now.isoformat(), "server_id": "s1", "kill": True}))
    with pytest.raises(RecordError, match="not Loadweir's log"):
        tail.read(now, now + timedelta(seconds=1))


def test_bad_input(tmp_path: Path) -> None:
    config = tmp_path / "c.yaml"
    for text in ("a: [", "just text"):
        config.write_text(text)
        with pytest.raises(RecordError):
            read_config(config)
    with pytest.raises(RecordError):
        LogTail(tmp_path / "missing")
    with pytest.raises(RecordError):
        Source(config, config, "file:///etc/passwd")
    with pytest.raises(ValueError, match="could not convert"):
        parse_metrics("loadweir_x abc")


def test_command_line(
    fake: FakeLoadweir, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["record", "--config", str(fake.config), "--log", str(fake.log)]
    args += ["--metrics", fake.url, "--seconds", "0.2", "--every", "0.1", "--out", str(tmp_path)]
    assert cli.main(args) == 0
    printed = capsys.readouterr()
    assert printed.err == "recording\n"
    path = printed.out.strip()
    assert cli.main(["show", path]) == 0
    out = capsys.readouterr().out
    assert "3 samples, 0 failed" in out
    assert "3 'retry'" in out
    assert cli.main(["show", str(tmp_path / "missing.json.gz")]) == 1
    assert "missing" in capsys.readouterr().err
