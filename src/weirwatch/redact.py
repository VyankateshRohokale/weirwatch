"""Removes secrets from text and data.

This catches secrets that have a telling name (password=...) or a known shape (a
GitHub token). It cannot catch a secret that looks like any other word.
"""

import re

from pydantic import JsonValue

REDACTED = "[REDACTED]"
MAX_TEXT = 2_000  # longer text is cut off; a client can request a very long path
_MAX_SCAN = 20_000  # limits the work for one text

_NAMES = (
    r"(?:token|passw(?:or)?d|pwd|secret|authorization|cookie|credentials?"
    r"|(?:api|access|private|secret)[_-]?key)"
)
_SECRET_NAME = re.compile(_NAMES + r"$", re.IGNORECASE)

# Every repeat has an upper limit, so that no text can make a search very slow.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----.*", re.DOTALL), REDACTED),
    # https://user:password@host
    (re.compile(r"(?<=://)[^/\s?#]{1,500}@"), REDACTED + "@"),
    (re.compile(r"\b(?:Bearer|Basic)\s{1,5}[\w.~+/=-]{8,4000}", re.IGNORECASE), REDACTED),
    # JSON web tokens, then keys of GitHub, Groq, OpenAI, Slack, AWS and Google
    (re.compile(r"\beyJ[\w-]{5,2000}\.[\w-]{5,2000}\.[\w-]{5,2000}"), REDACTED),
    (
        re.compile(r"\b(?:gh[pousr]_|github_pat_|gsk_|sk-|xox[abeprs]-|AKIA|AIza)[\w-]{10,500}"),
        REDACTED,
    ),
    # password=x, "api_key": "x"
    (
        re.compile(rf"({_NAMES}[\"']?\s{{0,5}}[=:]\s{{0,5}}[\"']?)[^\s\"'&,;}}]+", re.I),
        r"\1" + REDACTED,
    ),
    (re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}\.[\w.-]{1,190}"), REDACTED),  # e-mail address
]


def remove_secrets(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_text(text: str) -> str:
    text = remove_secrets(text[:_MAX_SCAN])
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "[CUT OFF]"
    return text


def redact(value: JsonValue) -> JsonValue:
    """Return a copy of value without secrets."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return redact_dict(value)
    return value


def redact_dict(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {
        redact_text(key): REDACTED
        if _SECRET_NAME.search(key) and item is not None
        else redact(item)
        for key, item in value.items()
    }
