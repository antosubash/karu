"""The shortcut that skips the search for secrets must never skip a text that holds one."""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable
from typing import Any

import pytest

from karu.log import _secret_text
from karu.log.scrubber import REDACTED, is_secret_key, scrub_value

parser: Any = importlib.import_module("re._parser")  # what ``re`` itself reads patterns with
op: Any = importlib.import_module("re._constants")

# These read a name or a value that another pattern found, or decide on the shortcut itself.
_HELPERS = {
    "OPTION_RE",
    "_BARE_VALUE_RE",
    "_BLOCK_RE",
    "_CONTINUED_RE",
    "_FLAT_RE",
    "_HEADER_OBJECT_END_RE",
    "_INDEX_RE",
    "_LINE_RE",
    "_MAY_HOLD_SECRET_RE",
    "_NONE_RE",
    "_OPENING_BRACKET_RE",
    "_OPENING_QUOTE_RE",
    "_PART_END_RE",
    "_QUERY_VALUE_RE",
    "_QUOTED_VALUE_RE",
    "_SEPARATOR_RE",
    "_TO_NEXT_BRACKET_RE",
    "_TWO_WORDS_RE",
    "_WORD_START_RE",
}
_SEARCHES = {
    name: pattern
    for name, pattern in vars(_secret_text).items()
    if isinstance(pattern, re.Pattern) and name not in _HELPERS
}
_NEEDED = re.compile(f"[{_secret_text._NEEDED_CHARACTERS}]")


def _always_has_one(items: Iterable[tuple[Any, Any]]) -> bool:
    """Whether each text that a parsed pattern matches has one of the needed characters."""
    return any(_item_has_one(code, value) for code, value in items)


def _item_has_one(code: Any, value: Any) -> bool:
    if code is op.LITERAL:
        return _NEEDED.fullmatch(chr(value)) is not None
    if code is op.IN:  # a set of characters: all of them must be needed ones
        return all(
            _item_has_one(kind, item) or (kind, item) == (op.CATEGORY, op.CATEGORY_SPACE)
            for kind, item in value
        )
    if code is op.SUBPATTERN:
        return _always_has_one(value[-1])
    if code is op.ATOMIC_GROUP:
        return _always_has_one(value)
    if code is op.BRANCH:
        return all(_always_has_one(branch) for branch in value[1])
    if code in (op.MAX_REPEAT, op.MIN_REPEAT, op.POSSESSIVE_REPEAT):
        return value[0] > 0 and _always_has_one(value[2])
    return False  # anything else, such as a lookahead, proves nothing


@pytest.mark.parametrize("name", _SEARCHES)
def test_every_match_has_a_character_that_the_shortcut_looks_for(name: str) -> None:
    pattern = _SEARCHES[name]
    assert _always_has_one(parser.parse(pattern.pattern, pattern.flags))


def test_the_proof_notices_a_pattern_that_needs_no_such_character() -> None:
    assert len(_SEARCHES) == 8
    for text in ("abc", "a=?", "(?:a=|b)", "[=a]", "(?==)a", "[^=]"):
        assert not _always_has_one(parser.parse(text)), text


def test_the_shortcut_skips_only_text_without_such_a_character_and_times() -> None:
    skips = _secret_text._MAY_HOLD_SECRET_RE
    for code in range(0x3100):
        text = f"ab{chr(code)}cd"
        assert (skips.match(text) is not None) is (_NEEDED.search(text) is not None)
    assert skips.match("2026-12-25T07:12:05.091284Z") is None
    for text in ("2026-12-25T07:12:05Z\n", "2026-12-25T07:12:05Z token=x", "pin:07:12"):
        assert skips.match(text) is not None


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
    before = _secret_text._is_secret_name.cache_info().currsize
    assert is_secret_key("x" * 100_000 + "_token")
    assert not is_secret_key("x" * 100_000)
    assert _secret_text._is_secret_name.cache_info().currsize == before


def test_extra_names_of_one_app_do_not_reach_another() -> None:
    assert scrub_value("x", key="pin_code", extra_secret_keys=["pin_code"]) == REDACTED
    assert scrub_value("x", key="pin_code") == "x"
