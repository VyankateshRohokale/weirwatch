import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fake_model import GOOD, ITEM, FakeModel, answer
from helpers import Event, build, requests
from test_investigator import call

from weirwatch import cli, investigator, page, report
from weirwatch.answer import Result, by_rules
from weirwatch.diagnosis import Diagnosis
from weirwatch.incident import save
from weirwatch.llm import LLMError

BAD = '</code></style><script>alert(1)</script>\n<img src=x onerror="alert(1)">\x1b[2J\u202e\'"&'


class Page(HTMLParser):
    """Collects what a browser would see."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attributes: list[tuple[str, str | None]] = []
        self.open: list[str] = []
        self.text = ""
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes += attrs
        if tag != "meta":
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        assert self.open.pop() == tag

    def handle_data(self, data: str) -> None:
        self.text += data


def hostile() -> tuple[Any, Result]:
    lines: list[Event] = [
        (1, {"event": "request_completed", "server_id": BAD, "path": BAD, "server_ms": 5}),
        (2, {"event": "retry", "from_server": BAD, "error": BAD}),
    ]
    item = build([*requests("s1", 20), *lines], {BAD: [1.0, 2.0]})
    metric: dict[str, Any] = {
        "kind": "metric",
        "series": BAD,
        "stat": "last",
        "from_second": 0,
        "to_second": 45,
    }
    evidence: list[dict[str, Any]] = [{"kind": "log", "id": f"L{n}"} for n in range(1, 8)]
    evidence += [{"kind": "log", "id": BAD}, metric | {"value": 2}, metric | {"value": 7}]
    texts = {"affected_server": BAD, "explanation": BAD, "suggested_fix": BAD}
    model = FakeModel(
        call("search_logs", contains=BAD), *[answer({"evidence": evidence} | texts)] * 2
    )
    return item, investigator.diagnose(item, model)


def test_page_shows_the_diagnosis() -> None:
    result = by_rules(ITEM)
    seen = Page(page.html(ITEM, result))
    assert seen.open == []
    for text in ("A server stopped", "s2 (affected)", "In the recording", "connection refused"):
        assert text in seen.text
    assert "fixed rules, no AI" in seen.text
    assert "How the model got there" not in seen.text


def test_page_shows_the_steps() -> None:
    model = FakeModel(call("search_logs", event="retry", limit=2), answer())
    seen = Page(page.html(ITEM, investigator.diagnose(ITEM, model)))
    assert '1. search_logs(event="retry", limit=2)' in seen.text
    assert "3 lines match. Showing 2" in seen.text
    assert "2 calls" in seen.text


def test_page_says_when_the_model_failed() -> None:
    result = investigator.diagnose(ITEM, FakeModel(LLMError("daily limit", blocked=True)))
    seen = Page(page.html(ITEM, result))
    assert "because the language model failed: daily limit" in seen.text
    assert "The model gave its diagnosis" not in seen.text


def test_page_has_no_way_in_for_hostile_text() -> None:
    item, result = hostile()
    assert result.source == "llm"
    text = page.html(item, result)
    seen = Page(text)
    assert not {"script", "img", "a", "form", "iframe", "link", "object"} & set(seen.tags)
    assert seen.tags.count("style") == 1
    names = {name for name, _ in seen.attributes}
    assert names <= {
        "lang", "charset", "http-equiv", "content", "name", "class", "title", "scope", "tabindex",
    }  # fmt: skip
    assert "\x1b" not in text
    assert "\u202e" not in text
    assert "alert(1)" in seen.text  # it is shown as text


def test_policy_forbids_everything_but_the_style() -> None:
    text = page.html(ITEM, by_rules(ITEM))
    policy = dict(Page(text).attributes)["content"]
    assert policy is not None
    assert "default-src 'none'" in text.replace("&#x27;", "'")
    assert "unsafe" not in text
    assert page._HASH in text
    assert re.search(r"<style>(.*?)</style>", text, re.DOTALL)[1] == page.STYLE  # type: ignore[index]


def test_page_without_requests() -> None:
    item = build([])
    assert "There were no requests" in page.html(item, by_rules(item))


def test_small_differences_do_not_look_large() -> None:
    item = build(requests("s1", 20) + requests("s2", 21))
    text = page.html(item, by_rules(item))
    assert set(re.findall(r'<td class="(s\d)"', text)) == {"s0"}
    item = build(requests("s1", 20) + requests("s2", 900))
    assert {"s0", "s6"} <= set(re.findall(r'<td class="(s\d)"', page.html(item, by_rules(item))))


def test_terminal_shows_the_diagnosis() -> None:
    text = report.text(ITEM, by_rules(ITEM))
    assert text.startswith("A server stopped (server_killed)")
    assert "[ok] L" in text
    assert "It changed nothing" in text


def test_terminal_gets_no_control_characters() -> None:
    text = report.text(*hostile())
    assert all(c.isprintable() or c == "\n" for c in text)
    assert text.count("[INVALID]") == 2
    lines = text.splitlines()
    assert not any(line.startswith("<img") for line in lines)


def test_every_cause_has_a_title() -> None:
    causes = Diagnosis.model_json_schema()["properties"]["cause"]["enum"]
    assert set(report.TITLES) == set(causes)
    assert GOOD["cause"] in causes


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = str(save(ITEM, tmp_path))
    out = tmp_path / "x.html"
    assert cli.main(["diagnose", path, "--html", str(out)]) == 0
    printed = capsys.readouterr()
    assert printed.out.startswith("A server stopped")
    assert "wrote" in printed.err
    assert out.read_text().startswith("<!DOCTYPE html>")
    before = Path(path).read_bytes()
    with pytest.raises(SystemExit):  # a slip must not overwrite a recording
        cli.main(["diagnose", path, "--html", path])
    assert Path(path).read_bytes() == before
