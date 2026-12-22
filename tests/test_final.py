import json
from pathlib import Path
from typing import Any

import pytest

from lab import demo, final, frozen
from lab.check import Case, load_cases
from lab.saved import Budget, SavedModel, append, read
from weirwatch.llm import LLMError, Reply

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


def play(folder: Path, model: Any, trial: Case | None = None) -> str | None:
    return final.go(folder, DEV, trial, 2, model, Budget(folder, BIG, BIG), "x")


def without_time(folder: Path) -> dict[str, Any]:
    return {
        path.name: [{k: v for k, v in row.items() if k not in ("time", "seconds")} for row in rows]
        for path in sorted(folder.glob("*.jsonl"))
        if (rows := [row for row in read(path) if "interrupted" not in row])
    }


def test_dry_run_continues_without_repeating(tmp_path: Path) -> None:
    lines = final.dry_run(DEV, 2, 60_000, 25, tmp_path)
    assert len(lines) > 3
    assert "no call made twice" in lines[-1]


def test_stop_in_the_middle_of_an_incident_loses_nothing(tmp_path: Path) -> None:
    whole = final.FakeModel()
    assert play(tmp_path / "whole", whole) is None

    broken = tmp_path / "broken"
    asked = 0
    # Call 9 is the third of an investigation. A crash, a lost connection, then a limit.
    for error in (
        KeyboardInterrupt(),
        LLMError("no answer", temporary=True),
        LLMError("limit", blocked=True),
    ):
        model = Breaking(9, error)
        if isinstance(error, KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                play(broken, model)
        else:
            assert play(broken, model) == str(error)
        asked += model.asked
    last = final.FakeModel()
    assert play(broken, last) is None
    assert asked + last.asked == whole.asked
    assert without_time(broken) == without_time(tmp_path / "whole")
    final.write_reports(broken)
    assert "error at Groq: 1." in (broken / "final.md").read_text()


def test_technical_trial_protects_the_test_set(tmp_path: Path) -> None:
    model = Breaking(1, LLMError("status 400: no such option"))
    assert "technical trial" in str(play(tmp_path, model, DEV[0]))
    assert not (tmp_path / "single.jsonl").exists()


def test_half_written_line_is_removed(tmp_path: Path) -> None:
    path = tmp_path / "x.jsonl"
    append(path, {"a": 1})
    with path.open("a") as f:
        f.write('{"a": 2')
    assert read(path) == [{"a": 1}]
    append(path, {"a": 3})
    assert read(path) == [{"a": 1}, {"a": 3}]


def test_budget_counts_24_hours_and_survives_a_restart(tmp_path: Path) -> None:
    clock = [0.0]

    def budget() -> Budget:
        return Budget(tmp_path, 10_000, 2, lambda: clock[0])

    class Small:
        def ask(self, *_: Any) -> Reply:
            return Reply(text="x", prompt_tokens=10, answer_tokens=5)

    model = SavedModel(tmp_path / "x.calls.jsonl", Small(), budget())
    model.start("a", 1)
    model.ask([], [], None)
    model.ask([], [], None)
    assert budget().used() == (30, 2)
    with pytest.raises(LLMError, match="daily limit"):
        budget().check(1)
    clock[0] = 24 * 3600 + 1
    budget().check(1)
    with pytest.raises(LLMError, match="daily limit"):
        budget().check(10_001)


def test_saved_reply_is_not_used_for_another_question(tmp_path: Path) -> None:
    model = SavedModel(tmp_path / "x.calls.jsonl", final.FakeModel(), Budget(tmp_path, BIG, BIG))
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
    limits = ["--tokens-per-day", "1", "--requests-per-day", "1"]
    monkeypatch.setattr("sys.argv", ["final", *limits])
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
