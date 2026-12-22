import http.client
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from weirwatch.diagnosis import Diagnosis
from weirwatch.llm import Groq, LLMError, _error, _seconds, plain_schema

GOOD = {
    "choices": [
        {
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{"function": {"name": "f", "arguments": "{}"}}]},
        }
    ],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
}
Answer = tuple[int, dict[str, str], Any]


class FakeGroq:
    """A real HTTP server that gives prepared answers."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests: list[tuple[str, dict[str, str], Any]] = []
        self.sleeps: list[float] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, dict(self.headers), body))
                status, headers, answer = fake.answers.pop(0)
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                for name, value in {"Content-Length": str(len(data)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        self.thread.start()
        self.model = Groq("secret-key", connect=self.connect, sleep=self.sleeps.append)

    def connect(self, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=timeout)

    def ask(self, *answers: Answer, content: str = "hi") -> Any:
        self.answers = list(answers)
        return self.model.ask([{"role": "user", "content": content}], [], "f")


@pytest.fixture
def groq() -> Iterator[FakeGroq]:
    fake = FakeGroq()
    yield fake
    fake.server.shutdown()
    fake.thread.join()
    fake.server.server_close()


def error(message: str = "no", code: str = "x") -> dict[str, Any]:
    return {"error": {"message": message, "code": code}}


def test_question_and_answer(groq: FakeGroq) -> None:
    reply = groq.ask((200, {}, GOOD))
    assert (reply.tool, reply.arguments, reply.error) == ("f", "{}", None)
    assert (reply.prompt_tokens, reply.answer_tokens) == (100, 20)
    path, headers, body = groq.requests[0]
    assert path == "/openai/v1/chat/completions"
    assert headers["Authorization"] == "Bearer secret-key"
    assert body["tool_choice"] == {"type": "function", "function": {"name": "f"}}
    assert body["max_completion_tokens"] > 0
    groq.answers = [(200, {}, GOOD)]
    groq.model.ask([], [], None)
    assert groq.requests[1][2]["tool_choice"] == "required"


def test_secrets_do_not_leave(groq: FakeGroq) -> None:
    groq.ask((200, {}, GOOD), content="x password=hunter2 gsk_abcdefghijklmnop y")
    sent = json.dumps(groq.requests[0][2])
    assert "hunter2" not in sent
    assert "gsk_" not in sent


@pytest.mark.parametrize("status", [429, 500, 503])
def test_short_problems_are_retried(groq: FakeGroq, status: int) -> None:
    assert groq.ask((status, {}, error()), (status, {}, b"<html>"), (200, {}, GOOD)).tool == "f"
    assert len(groq.sleeps) == 2
    assert 1 <= groq.sleeps[0] <= 2 <= groq.sleeps[1] <= 4


def test_retries_end(groq: FakeGroq) -> None:
    with pytest.raises(LLMError, match="gave up after 3") as caught:
        groq.ask(*[(500, {}, error())] * 5)
    assert not caught.value.blocked
    assert len(groq.requests) == 3
    assert len(groq.sleeps) == 2


def test_waits_as_long_as_asked(groq: FakeGroq) -> None:
    groq.ask((429, {"retry-after": "30"}, error()), (200, {}, GOOD))
    assert groq.sleeps == [30]


def test_daily_limit_stops_at_once(groq: FakeGroq) -> None:
    with pytest.raises(LLMError, match="limit reached") as caught:
        groq.ask((429, {"retry-after": "4000"}, error("per day")))
    assert caught.value.blocked
    assert groq.sleeps == []


def test_waits_for_the_limit_per_minute(groq: FakeGroq) -> None:
    low = {"x-ratelimit-remaining-tokens": "50", "x-ratelimit-reset-tokens": "7.5s"}
    groq.ask((200, low, GOOD))
    assert groq.sleeps == []
    groq.ask((200, {}, GOOD))
    assert groq.sleeps == [pytest.approx(7.5, abs=1)]


@pytest.mark.parametrize(
    ("status", "blocked"), [(401, True), (404, True), (413, True), (422, False)]
)
def test_wrong_requests_are_not_repeated(groq: FakeGroq, status: int, blocked: bool) -> None:
    with pytest.raises(LLMError) as caught:
        groq.ask((status, {}, error()))
    assert caught.value.blocked == blocked
    assert len(groq.requests) == 1
    assert "secret-key" not in str(caught.value)


def test_redirect_is_not_followed(groq: FakeGroq) -> None:
    there = f"http://127.0.0.1:{groq.server.server_port}/elsewhere"
    with pytest.raises(LLMError, match="status 307"):
        groq.ask((307, {"Location": there}, error()))
    assert len(groq.requests) == 1


def test_unusable_answers(groq: FakeGroq) -> None:
    assert groq.ask((400, {}, error("bad call", "tool_use_failed"))).error == "bad call"
    cut = {**GOOD, "choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
    assert "cut off" in groq.ask((200, {}, cut)).error
    answers: list[Any] = [b"not json", [], {}, {**GOOD, "choices": []}, {**GOOD, "usage": None}]
    for strange in answers:
        with pytest.raises(LLMError, match="unknown format"):
            groq.ask((200, {}, strange))


def test_unreachable_server_and_huge_answer(groq: FakeGroq) -> None:
    with pytest.raises(LLMError, match="no answer"):
        groq.ask(*[(200, {}, b"x" * 1_000_001)] * 3)
    model = Groq("k", connect=lambda _: http.client.HTTPConnection("127.0.0.1", 1, timeout=1))
    model._sleep = lambda _: None
    with pytest.raises(LLMError, match="no answer"):
        model.ask([], [], None)


def test_slow_answer_times_out(groq: FakeGroq) -> None:
    groq.model._timeout = 0
    groq.model._connect = lambda _: groq.connect(5)
    with pytest.raises(LLMError, match="TimeoutError"):
        groq.ask(*[(200, {}, GOOD)] * 3)


@pytest.mark.parametrize("key", ["", "  ", "a\nb", "a b"])
def test_key_is_checked(key: str) -> None:
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        Groq(key)


def test_times() -> None:
    texts = ["7.66s", "2m59.56s", "1h2m3s", "120ms", "30", "5m", "soon", "", None]
    assert [_seconds(text) for text in texts] == [
        7.66, 179.56, 3723, 0.12, 30, 300, None, None, None,
    ]  # fmt: skip


def test_form_asks_for_the_kind_of_evidence() -> None:
    kinds = plain_schema(Diagnosis)["properties"]["evidence"]["items"]["anyOf"]
    assert all("kind" in kind["required"] for kind in kinds)


def test_account_id_is_not_kept() -> None:
    raw = b'{"error": {"code": "x", "message": "Limit reached in organization `org_01abc`"}}'
    assert _error(raw) == ("x", "Limit reached in organization `org_...`")
