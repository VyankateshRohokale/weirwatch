"""Talks to the language model at Groq over HTTPS, with limits on time and retries."""

import http.client
import json
import random
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from weirwatch.redact import remove_secrets

HOST = "api.groq.com"
PATH = "/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-120b"
KEY_VARIABLE = "GROQ_API_KEY"

MAX_ATTEMPTS = 3
MAX_ANSWER_TOKENS = 2_500  # includes the model's hidden reasoning
MAX_QUESTION = 5_300  # tokens; with the answer it stays below the 8,000 a minute of the free plan
MAX_RESPONSE_BYTES = 1_000_000
MAX_WAIT = 90  # seconds; a longer wait means that the daily limit is used up

Message = dict[str, Any]
Tool = dict[str, Any]


class LLMError(Exception):
    """The model gave no answer.

    blocked: asking about another incident would fail too.
    temporary: the connection or the provider failed, and the same question may work later.
    wait: how many seconds the provider asked to wait.
    """

    def __init__(
        self, message: str, blocked: bool = False, temporary: bool = False, wait: float = 0
    ) -> None:
        super().__init__(message)
        self.blocked = blocked
        self.temporary = temporary
        self.wait = wait


class Reply(BaseModel):
    model_config = ConfigDict(frozen=True)

    tool: str | None = None
    arguments: str = ""
    text: str = ""
    error: str | None = None  # why the answer cannot be used
    prompt_tokens: int = 0
    answer_tokens: int = 0
    seconds: float = 0  # without waiting for limits and retries


class Model(Protocol):
    """What the approaches need. Tests use a fake one."""

    def ask(self, messages: list[Message], tools: list[Tool], force: str | None) -> Reply:
        """The model has to call a tool: the one named by force, or any."""
        ...


def _connect(timeout: float) -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(HOST, timeout=timeout)


class Groq:
    """http.client does not follow redirects, so the key goes to HOST and nowhere else."""

    def __init__(
        self,
        key: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 60,
        connect: Callable[[float], http.client.HTTPConnection] = _connect,
        sleep: Callable[[float], None] = time.sleep,
        attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._key = key.strip()
        if not re.fullmatch(r"[!-~]+", self._key):
            raise LLMError(f"{KEY_VARIABLE} is empty or has invalid characters", blocked=True)
        self.model = model
        self._timeout = timeout
        self._connect = connect
        self._sleep = sleep
        self._attempts = attempts
        self._tokens_left: float | None = None
        self._reset_at = 0.0

    def ask(self, messages: list[Message], tools: list[Tool], force: str | None) -> Reply:
        body = {
            "model": self.model,
            # The last gate: whatever a caller puts in a message, known secrets stay here.
            "messages": [_clean(message) for message in messages],
            "tools": tools,
            "tool_choice": {"type": "function", "function": {"name": force}}
            if force
            else "required",
            "max_completion_tokens": MAX_ANSWER_TOKENS,
            "include_reasoning": False,
        }
        data = json.dumps(body).encode()
        self._pace(estimate_tokens(data.decode()) + MAX_ANSWER_TOKENS)
        problem, asked_wait = "", 0.0
        for attempt in range(self._attempts):
            wait = 2**attempt * random.uniform(1, 2)  # noqa: S311 - not for security
            begin = time.monotonic()
            try:
                status, headers, raw = self._send(data)
            except (OSError, http.client.HTTPException) as err:
                problem = f"no answer: {type(err).__name__}"
            else:
                self._remember(headers)
                if status == 200:
                    return _parse(raw, time.monotonic() - begin)
                code, message = _error(raw)
                problem = f"status {status}: {message}"
                if status == 400 and code == "tool_use_failed":
                    # The model wrote a call that does not fit the tool. That is its mistake.
                    return Reply(error=message, seconds=time.monotonic() - begin)
                if status == 429:
                    asked_wait = _seconds(headers.get("retry-after")) or 0
                    wait = max(wait, asked_wait)
                    if wait > MAX_WAIT:
                        raise LLMError(f"limit reached, {problem}", blocked=True)
                elif status < 500 and status != 408:
                    raise LLMError(problem, blocked=status in (401, 403, 404, 413))
            if attempt + 1 < self._attempts:
                self._sleep(wait)
        raise LLMError(
            f"gave up after {self._attempts} attempts, {problem}", temporary=True, wait=asked_wait
        )

    def _send(self, data: bytes) -> tuple[int, dict[str, str], bytes]:
        deadline = time.monotonic() + self._timeout
        connection = self._connect(self._timeout)
        try:
            headers = {
                "Authorization": f"Bearer {self._key}",
                "Content-Type": "application/json",
                "User-Agent": "python-client",
            }
            connection.request("POST", PATH, body=data, headers=headers)
            response = connection.getresponse()
            raw = b""
            # The socket timeout is per read. This loop limits the whole answer.
            while chunk := response.read1(65_536):
                raw += chunk
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise http.client.HTTPException("answer too large")
                if time.monotonic() > deadline:
                    raise TimeoutError
            found = {name.lower(): value for name, value in response.getheaders()}
            return response.status, found, raw
        finally:
            connection.close()

    def _remember(self, headers: dict[str, str]) -> None:
        left, reset = (
            _seconds(headers.get(f"x-ratelimit-{name}-tokens")) for name in ("remaining", "reset")
        )
        if left is not None and reset is not None:
            self._tokens_left, self._reset_at = left, time.monotonic() + reset

    def _pace(self, needed: int) -> None:
        """Wait for the token limit per minute instead of running into it."""
        if self._tokens_left is not None and self._tokens_left < needed:
            self._sleep(min(MAX_WAIT, max(0, self._reset_at - time.monotonic())))
        self._tokens_left = None


def plain_schema(kind: type[BaseModel]) -> dict[str, Any]:
    """Describe a form with every $ref written out, because not every model can follow one."""
    schema = kind.model_json_schema()
    definitions = schema.pop("$defs", {})

    def plain(value: Any, names: bool = False) -> Any:
        if isinstance(value, list):
            return [plain(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            return plain(definitions[value["$ref"].rsplit("/", 1)[1]])
        fixed = [n for n, item in value.get("properties", {}).items() if "const" in item]
        if fixed and not names:
            # A field with one possible value has a default, but a model has to write it.
            value = value | {"required": [*fixed, *value.get("required", [])]}
        return {
            "anyOf" if name == "oneOf" else name: plain(item, names=name == "properties")
            for name, item in value.items()
            # Under "properties" the keys are names of fields, and all of them stay.
            if names
            or name not in ("discriminator", "title", "description" if value is schema else "")
        }

    result: dict[str, Any] = plain(schema)
    return result


def estimate_tokens(text: str) -> int:
    """A careful guess: numbers and IDs need more tokens than plain English."""
    return len(text) // 3


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return remove_secrets(value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {name: _clean(item) for name, item in value.items()}
    return value


def _seconds(text: str | None) -> float | None:
    """Read 7.66s, 2m59.56s, 120ms or a plain number."""
    match = re.fullmatch(
        r"(?:(\d{1,5})h)?(?:(\d{1,5})m)?(?:(\d{1,9}(?:\.\d{1,9})?)(ms|s)?)?", text or ""
    )
    if not text or not match:
        return None
    hours, minutes, seconds, unit = match.groups()
    last = float(seconds or 0) / (1000 if unit == "ms" else 1)
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + last


def _error(raw: bytes) -> tuple[str, str]:
    try:
        error = json.loads(raw)["error"]
        code, message = str(error.get("code")), str(error["message"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return "", "no details"
    # Messages about limits name the account, and saved results are public.
    return code, re.sub(r"\borg_\w+", "org_...", remove_secrets(message))[:300]


def _parse(raw: bytes, seconds: float) -> Reply:
    try:
        data = json.loads(raw)
        choice, usage = data["choices"][0], data["usage"]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        call = calls[0]["function"] if calls else {}
        return Reply(
            tool=call.get("name"),
            arguments=call.get("arguments") or "",
            text=message.get("content") or "",
            error="the answer was cut off" if choice.get("finish_reason") == "length" else None,
            prompt_tokens=usage["prompt_tokens"],
            answer_tokens=usage["completion_tokens"],
            seconds=seconds,
        )
    except (ValueError, LookupError, TypeError, AttributeError) as err:
        raise LLMError("the answer has an unknown format") from err
