"""The shortcut that skips the search for secrets must never skip a text that holds one."""

from __future__ import annotations

import itertools

import pytest

from karu.log import scrubber
from karu.log.scrubber import REDACTED, is_secret_key, scrub_value

_PATTERNS = (
    scrubber._DATABASE_USERINFO_RE,
    scrubber._URL_USERINFO_RE,
    scrubber._INLINE_BEARER_RE,
    scrubber._INLINE_BASIC_RE,
    scrubber._QUERY_NAME_RE,
    scrubber._FIELD_NAME_RE,
)
_PIECES = (
    "redis", "http", "://", ":", "u", "@", "Bearer", "basic", "aB3+", "?", "&", "=",
    "'", '"', "(", "b", "password", ",", " ", "\n", "\u00a0", "/",
)  # fmt: skip


def test_every_text_that_a_pattern_matches_is_searched() -> None:
    texts = ("".join(p) for size in range(1, 5) for p in itertools.product(_PIECES, repeat=size))
    skipped = [text for text in texts if scrubber._MAY_HOLD_SECRET_RE.search(text) is None]
    assert skipped
    assert not [text for text in skipped if any(pattern.search(text) for pattern in _PATTERNS)]


@pytest.mark.parametrize(
    "text",
    [
        "redis://u:hunter2@host",
        "http://u:hunter2@host",
        "Bearer\u00a0hunter2",
        "Basic aHVudGVyMg==",
        "/reset?token=hunter2",
        "password='hunter2'",
        "{'password':'hunter2'}",
        "('password','hunter2'), ('password', 'hunter2')".partition(", ")[2],
    ],
)
def test_the_shortcut_keeps_redacting(text: str) -> None:
    cleaned = scrub_value(text)
    assert REDACTED in cleaned
    assert "hunter2" not in cleaned
    assert "aHVudGVyMg" not in cleaned


def test_plain_text_comes_back_unchanged() -> None:
    for text in ("/api/ping", "2026-12-25T07:12:05.091284Z", "GET", "a" * 32, ""):
        assert scrub_value(text) is text


def test_long_names_are_checked_but_not_kept() -> None:
    before = scrubber._is_secret_name.cache_info().currsize
    assert is_secret_key("x" * 100_000 + "_token")
    assert not is_secret_key("x" * 100_000)
    assert scrubber._is_secret_name.cache_info().currsize == before


def test_extra_names_of_one_app_do_not_reach_another() -> None:
    assert scrub_value("x", key="pin_code", extra_secret_keys=["pin_code"]) == REDACTED
    assert scrub_value("x", key="pin_code") == "x"
