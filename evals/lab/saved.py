"""Saves every reply of a model at once, so that no call is ever made or paid for twice."""

import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from weirwatch.llm import MAX_ANSWER_TOKENS, LLMError, Message, Model, Reply, Tool, estimate_tokens

DAY = 24 * 3600
CALLS = ".calls.jsonl"


def read(path: Path) -> list[dict[str, Any]]:
    """Read a file with one JSON object per line. A half-written last line is removed."""
    if not path.exists():
        return []
    data = path.read_bytes()
    whole = data[: data.rfind(b"\n") + 1]
    if whole != data:
        with path.open("r+b") as f:
            f.truncate(len(whole))
    return [json.loads(line) for line in whole.splitlines()]


def append(path: Path, row: dict[str, Any]) -> None:
    with path.open("ab") as f:
        f.write(json.dumps(row).encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())


class Budget:
    """Stops before a daily limit. It counts the last 24 hours, whenever the provider's day ends."""

    def __init__(
        self, folder: Path, tokens: int, requests: int, now: Callable[[], float] = time.time
    ) -> None:
        self.tokens, self.requests, self.now = tokens, requests, now
        self._used = [
            (row["time"], row["reply"]["prompt_tokens"] + row["reply"]["answer_tokens"])
            for path in folder.glob(f"*{CALLS}")
            for row in read(path)
            if "reply" in row
        ]

    def used(self) -> tuple[int, int]:
        """Return the tokens and the requests of the last 24 hours."""
        recent = [tokens for at, tokens in self._used if at > self.now() - DAY]
        return sum(recent), len(recent)

    def check(self, needed: int) -> None:
        tokens, requests = self.used()
        if tokens + needed > self.tokens or requests + 1 > self.requests:
            raise LLMError(
                f"daily limit: {tokens:,} tokens and {requests} requests in the last 24 hours",
                blocked=True,
            )

    def add(self, reply: Reply) -> None:
        self._used.append((self.now(), reply.prompt_tokens + reply.answer_tokens))


class SavedModel:
    """Answers from the file if a call was made before, and asks the real model otherwise.

    An investigation that stopped halfway runs again from its beginning. Its first calls come
    from the file, so it arrives at the same point without a request.
    """

    def __init__(self, path: Path, model: Model, budget: Budget) -> None:
        self._path, self._model, self._budget = path, model, budget
        self._saved = {
            (row["id"], row["run"], row["call"]): row for row in read(path) if "reply" in row
        }
        self._now_at = ("", 0)
        self._call = 0

    def start(self, incident: str, run: int) -> None:
        self._now_at, self._call = (incident, run), 0

    def ask(self, messages: list[Message], tools: list[Tool], force: str | None) -> Reply:
        self._call += 1
        key = (*self._now_at, self._call)
        about = {"id": key[0], "run": key[1], "call": key[2]}
        question = json.dumps([messages, tools, force])
        digest = hashlib.sha256(question.encode()).hexdigest()[:16]
        if saved := self._saved.get(key):
            if saved["question"] != digest:
                raise SystemExit(f"{self._path.name}: call {key} was about another question")
            return Reply.model_validate(saved["reply"])
        self._budget.check(estimate_tokens(question) + MAX_ANSWER_TOKENS)
        at = self._budget.now()
        try:
            reply = self._model.ask(messages, tools, force)
        except LLMError as err:
            if not err.temporary:
                raise
            # A lost connection says nothing about the model, so it is no wrong answer.
            append(self._path, about | {"time": at, "interrupted": str(err)})
            raise LLMError(str(err), blocked=True) from err
        self._budget.add(reply)
        row = about | {"time": at, "question": digest, "reply": reply.model_dump()}
        append(self._path, row)
        self._saved[key] = row
        return reply
