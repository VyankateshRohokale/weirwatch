"""Keeps the limits of the provider and saves every reply of a model at once.

So no reply is lost, and no answered call is ever made or paid for twice.
"""

import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from weirwatch.llm import MAX_ANSWER_TOKENS, LLMError, Message, Model, Reply, Tool, estimate_tokens

MINUTE, DAY = 60, 24 * 3600
PATIENCE = 30 * 60  # seconds; a longer wait stops the test until the next day
ATTEMPTS = 3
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


@dataclass(frozen=True)
class Limits:
    requests_per_minute: int = 10
    requests_per_day: int = 100
    tokens_per_minute: int = 8_000
    tokens_per_day: int = 200_000


class Budget:
    """Waits for the limits per minute and stops before the limits per day.

    It counts the last 60 seconds and the last 24 hours, whenever the provider's day begins.
    Failed requests count too.
    """

    def __init__(
        self,
        folder: Path,
        limits: Limits,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limits, self.now, self.sleep = limits, now, sleep
        self._used = sorted(
            (row["time"], row["tokens"]) for path in folder.rglob(f"*{CALLS}") for row in read(path)
        )

    def used(self) -> tuple[int, int]:
        """Return the requests and the tokens of the last 24 hours."""
        recent = [tokens for at, tokens in self._used if at > self.now() - DAY]
        return len(recent), sum(recent)

    def pause(self, needed: int) -> float:
        """Return how many seconds to wait before a request with that many tokens."""
        limits = self.limits
        return max(
            self._pause(needed, MINUTE, limits.requests_per_minute, limits.tokens_per_minute),
            self._pause(needed, DAY, limits.requests_per_day, limits.tokens_per_day),
        )

    def _pause(self, needed: int, window: int, requests: int, tokens: int) -> float:
        if needed > tokens or requests < 1:
            raise SystemExit(f"a request with {needed:,} tokens can never keep the limits")
        now = self.now()
        recent = [(at, used) for at, used in self._used if at > now - window]
        total, wait = sum(used for _, used in recent), 0.0
        for number, (at, used) in enumerate(recent):
            if len(recent) - number < requests and total + needed <= tokens:
                break
            total -= used
            wait = at + window - now + 1
        return wait

    def wait(self, needed: int) -> None:
        while (pause := self.pause(needed)) > 0:
            if pause > PATIENCE:
                requests, tokens = self.used()
                again = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.now() + pause))
                raise LLMError(
                    f"daily limit: {requests} requests and {tokens:,} tokens in the last 24 "
                    f"hours. Go on after {again}",
                    blocked=True,
                )
            self.sleep(pause)

    def add(self, tokens: int) -> float:
        """Count a request at its end, so that it is never forgotten too early."""
        at = self.now()
        self._used.append((at, tokens))
        return at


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

        needed = estimate_tokens(question) + MAX_ANSWER_TOKENS
        for attempt in range(1, ATTEMPTS + 1):
            self._budget.wait(needed)
            try:
                reply = self._model.ask(messages, tools, force)
            except LLMError as err:
                if not (err.temporary or err.blocked):
                    raise
                # A limit or a lost connection says nothing about the model. So it is no wrong
                # answer. Its tokens are unknown, so the most possible are counted.
                at = self._budget.add(needed)
                append(self._path, about | {"time": at, "tokens": needed, "no_answer": str(err)})
                if err.blocked or attempt == ATTEMPTS:
                    raise LLMError(str(err), blocked=True) from err
                self._budget.sleep(max(err.wait, 5 * 2**attempt))
                continue
            tokens = reply.prompt_tokens + reply.answer_tokens or needed
            at = self._budget.add(tokens)
            row = about | {"time": at, "tokens": tokens, "question": digest}
            row["reply"] = reply.model_dump()
            append(self._path, row)
            self._saved[key] = row
            return reply
        raise AssertionError("not reached")
