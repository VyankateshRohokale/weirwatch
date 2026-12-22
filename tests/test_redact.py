import time

import pytest

from weirwatch.redact import MAX_TEXT, redact, redact_text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("dial http://admin:hunter2@10.0.0.1:80/x failed", "hunter2"),
        ("postgres://u:p@ss@db/x", "ss@"),
        ("Authorization: Bearer abc.def-123456", "abc.def"),
        ("authorization=Basic dXNlcjpwYXNz", "dXNl"),
        ("/login?user=bob&password=hunter2&x=1", "hunter2"),
        ('{"api_key": "hunter2"}', "hunter2"),
        ("X-API-Key: hunter2", "hunter2"),
        ("DB_PASSWORD=hunter2", "hunter2"),
        ("key gsk_0123456789abcdefABCDEF end", "0123456789"),
        ("/x/ghp_0123456789abcdefABCDEF", "0123456789"),
        ("t=eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSM", "eyJ"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n", "MIIE"),
        ("mail from jo.doe+x@example.com", "jo.doe"),
    ],
)
def test_secrets_in_text_are_removed(text: str, secret: str) -> None:
    assert secret in text
    result = redact_text(text)
    assert secret not in result
    assert "[REDACTED]" in result


@pytest.mark.parametrize(
    "text",
    [
        'Get "http://127.0.0.1:41234/healthz": connect: connection refused',
        "7.5 requests in flight per server is above 6",
        "ESQOKBJSEGJQ6WCDH5YKTLO3FW",
        'loadweir_server_latency_seconds_bucket{server="s1",le="+Inf"}',
        "/api/tokens/list",
        "task-0123456789-abcdef",
    ],
)
def test_normal_text_is_unchanged(text: str) -> None:
    assert redact_text(text) == text


def test_secret_names_hide_any_value() -> None:
    data = redact(
        {
            "adminToken": 12345,
            "proxy": [{"client_secret": {"a": "b"}, "max_tokens": 5}],
            "password": None,
            "ghp_0123456789abcdef": 1,
        }
    )
    assert data == {
        "adminToken": "[REDACTED]",
        "proxy": [{"client_secret": "[REDACTED]", "max_tokens": 5}],
        "password": None,
        "[REDACTED]": 1,
    }


def test_long_text_is_cut_off() -> None:
    assert len(redact_text("a/" * 5_000)) < MAX_TEXT + 20


@pytest.mark.parametrize("part", ["a", "eyJ-", "eyJa.", "://a", "sk-", "token", "a@", "Basic "])
def test_hostile_text_is_not_slow(part: str) -> None:
    begin = time.perf_counter()
    redact_text(part * 200_000)
    assert time.perf_counter() - begin < 1
