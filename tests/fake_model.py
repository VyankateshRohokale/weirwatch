import json
from typing import Any

from helpers import build, requests
from test_rules import refused

from weirwatch.answer import SUBMIT
from weirwatch.llm import LLMError, Reply, estimate_tokens

ITEM = build(requests("s1", 20) + requests("s2", 20) + refused("s2"), {"x": [1, 2, 3]})
GOOD: dict[str, Any] = {
    "cause": "server_killed",
    "affected_server": "s2",
    "confidence": "high",
    "evidence": [{"kind": "log", "id": "L1"}],
    "explanation": "It is gone.",
    "suggested_fix": "Restart it.",
}


def answer(change: dict[str, Any] | None = None, **extra: Any) -> Reply:
    arguments = json.dumps(GOOD | (change or {}))
    values = {"tool": SUBMIT, "arguments": arguments, "prompt_tokens": 10}
    return Reply(**(values | {"answer_tokens": 5, "seconds": 1} | extra))


class FakeModel:
    def __init__(self, *replies: Reply | LLMError) -> None:
        self.replies = list(replies)
        self.asked: list[str] = []
        self.forced: list[str | None] = []
        self.sizes: list[int] = []
        self.offered: list[list[str]] = []

    def ask(self, messages: Any, tools: Any, force: str | None) -> Reply:
        assert force in (None, SUBMIT)
        self.forced.append(force)
        self.offered.append([tool["function"]["name"] for tool in tools])
        self.sizes.append(estimate_tokens(json.dumps([messages, tools])))
        self.asked.append(json.dumps(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, LLMError):
            raise reply
        return reply
