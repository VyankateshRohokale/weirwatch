import json
from pathlib import Path
from typing import Any

import pytest

from lab import demo, final, frozen
from lab.check import load_cases
from lab.saved import Budget, Limits, SavedModel, append, read
from weirwatch.llm import LLMError

DEV = [case for case in load_cases() if case.split == "dev"][:3]
BIG = 10**9


class Breaking(final.FakeModel):
    """Fails at one call."""

    def __init__(self, at: int, error: BaseException) -> None:
        super().__init__()
        self.at, self.error = at, error

    def ask(self, *args: Any) -> Any:
        if self.asked + 1 == self.at:
            raise self.error
        return super().ask(*args)


def play(folder: Path, model: Any) -> str | None:
    return final.go(folder, DEV, 2, model, big(folder), "x")


def big(folder: Path) -> Budget:
    return Budget(folder, Limits(BIG, BIG, BIG, BIG), sleep=lambda _: None)


def without_time(folder: Path) -> dict[str, Any]:
    return {
        path.name: [{k: v for k, v in row.items() if k not in ("time", "seconds")} for row in rows]
        for path in sorted(folder.glob("*.jsonl"))
        if (rows := [row for row in read(path) if "no_answer" not in row])
    }


def test_dry_run_keeps_all_limits_and_repeats_nothing(tmp_path: Path) -> None:
    lines = final.dry_run(final.stand_ins(DEV, 5), 2, Limits(3, 25, 8_000, 60_000), tmp_path)
    assert sum(line.startswith("day") for line in lines) > 2
    assert "All limits kept, nothing twice" in lines[-1]


def test_strict_provider_notices_a_broken_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Budget, "wait", lambda *_: None)
    with pytest.raises(AssertionError, match="a limit was broken"):
        final.dry_run(DEV, 1, Limits(), tmp_path)


def test_stop_in_the_middle_of_an_incident_loses_nothing(tmp_path: Path) -> None:
    whole = final.FakeModel()
    assert play(tmp_path / "whole", whole) is None

    broken = tmp_path / "broken"
    # Call 6 is the third of an investigation. A crash, then a limit in the same place.
    crashed = Breaking(6, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        play(broken, crashed)
    limited = Breaking(1, LLMError("limit", blocked=True))
    assert play(broken, limited) == "limit"
    last = final.FakeModel()
    assert play(broken, last) is None
    assert crashed.asked + last.asked == whole.asked
    assert without_time(broken) == without_time(tmp_path / "whole")
    assert "lost connections: 1." in (broken / "final.md").read_text()


def test_lost_connection_is_tried_again_and_is_no_wrong_answer(tmp_path: Path) -> None:
    lost = LLMError("no answer", temporary=True)

    class Offline(final.FakeModel):
        def ask(self, *_: Any) -> Any:
            self.asked += 1
            raise lost

    offline = Offline()
    assert play(tmp_path, offline) == "no answer"
    assert offline.asked == 3
    assert len(read(tmp_path / "single.jsonl")) == 1  # only the description of the run
    assert play(tmp_path, final.FakeModel()) is None
    assert "| No usable answer from the model | 0/6 (0%) |" in (tmp_path / "single.md").read_text()


def test_trial_stops_without_a_usable_answer(tmp_path: Path) -> None:
    model = Breaking(1, LLMError("status 400: no such option"))
    assert "in the trial" in str(final.try_out(tmp_path, DEV[0], model, big(tmp_path), "x"))


def test_progress_shows_no_quality(tmp_path: Path) -> None:
    play(tmp_path, final.FakeModel())
    text = final.progress(tmp_path, 3, 2, big(tmp_path))
    assert "run 1: 3/3, run 2: 3/3" in text
    assert "orrect" not in text


def test_half_written_line_is_removed(tmp_path: Path) -> None:
    path = tmp_path / "x.jsonl"
    append(path, {"a": 1})
    with path.open("a") as f:
        f.write('{"a": 2')
    assert read(path) == [{"a": 1}]
    append(path, {"a": 3})
    assert read(path) == [{"a": 1}, {"a": 3}]


def test_budget_waits_for_a_minute_and_stops_for_a_day(tmp_path: Path) -> None:
    clock = final.Clock()

    def budget(*limits: int) -> Budget:
        return Budget(tmp_path, Limits(*limits), clock.now, clock.sleep)

    path = tmp_path / "x.calls.jsonl"
    for second, tokens in ((0, 3_000), (10, 4_000)):
        append(path, {"time": second, "tokens": tokens})
    clock.time = 20
    assert budget(10, 100, 8_000, 200_000).pause(1_000) == 0
    assert budget(10, 100, 8_000, 200_000).pause(1_001) == 41  # the first is a minute old
    assert budget(10, 100, 8_000, 200_000).pause(4_001) == 51  # and the second
    assert budget(2, 100, 8_000, 200_000).pause(1) == 41
    budget(2, 100, 8_000, 200_000).wait(1)
    assert clock.time == 61
    for limits in ((10, 2, 8_000, 200_000), (10, 100, 8_000, 7_500)):
        with pytest.raises(LLMError, match="daily limit: 2 requests and 7,000") as stopped:
            budget(*limits).wait(1_000)
        assert stopped.value.blocked
    clock.time = 24 * 3600 - 60  # the next day at nearly the same time: a short wait is fine
    budget(10, 2, 8_000, 200_000).wait(1_000)
    assert clock.time == 24 * 3600 + 1
    with pytest.raises(SystemExit, match="never keep"):
        budget(10, 100, 8_000, 200_000).wait(8_001)


def test_saved_reply_is_not_used_for_another_question(tmp_path: Path) -> None:
    model = SavedModel(tmp_path / "x.calls.jsonl", final.FakeModel(), big(tmp_path))
    model.start("a", 1)
    model.ask([{"role": "user", "content": "1"}], [], None)
    model.start("a", 1)
    with pytest.raises(SystemExit, match="another question"):
        model.ask([{"role": "user", "content": "2"}], [], None)


def test_real_test_refuses_changed_code_before_it_reads_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = frozen.current() | {"src/weirwatch/rules.py": "different"}
    file = tmp_path / "frozen.json"
    file.write_text(json.dumps(kept))
    monkeypatch.setattr(frozen, "FILE", file)
    monkeypatch.setattr(final, "FOLDER", tmp_path / "final")
    monkeypatch.setattr("sys.argv", ["final"])
    with pytest.raises(SystemExit):
        final.main()
    assert "src/weirwatch/rules.py" in capsys.readouterr().err
    assert not (tmp_path / "final").exists()


def test_nothing_changed_since_the_freeze() -> None:
    assert frozen.changed() == []


def test_demo_says_what_is_not_tested(tmp_path: Path) -> None:
    results = tmp_path / "results"
    play(results, final.FakeModel())
    (results / "rules.jsonl").rename(results / "rules-dev.jsonl")
    count = demo.build(DEV, results, "dev", tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text()
    assert index.count(demo.NOT_TESTED) == 2 * count
    assert "<script" not in index

    (results / "single.jsonl").rename(results / "single-dev.jsonl")
    demo.build(DEV, results, "dev", tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text()
    assert index.count(demo.NOT_TESTED) == count
    assert len(list((tmp_path / "site").glob("*-single.html"))) == count
