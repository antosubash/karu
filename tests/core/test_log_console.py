"""What ``LOG_FORMAT=console`` prints of text that came from outside."""

from __future__ import annotations

import io

from karu.config import LogConfig
from karu.log.logger import create_logger


def _printed(event: str, *, error: str | None = None, **values: object) -> str:
    stream = io.StringIO()
    logger = create_logger(LogConfig(format="console"), stream=stream)
    if error is None:
        logger.info(event, **values)
    else:
        try:
            raise ValueError(error)
        except ValueError:
            logger.exception(event, **values)
    return stream.getvalue()


def test_control_characters_are_escaped() -> None:
    text = "a\x1b[2J\x07\x9b\rb\tc"
    path = "/x/\x1b[2J"  # printed as it is, without quotes
    shown = _printed(text, error=text, path=path, **{f"key {text}": text})
    assert not {"\x1b", "\x07", "\x9b", "\r"} & set(shown)
    assert "a\\x1b[2J\\x07\\x9b\\rb\tc" in shown
    assert "ValueError: a\\x1b[2J" in shown


def test_the_next_lines_of_a_message_do_not_look_like_entries() -> None:
    shown = _printed("one\ntwo", **{"a\nb": 1})
    assert [line[:7] for line in shown.splitlines()[1:]] == ["    two"]


def test_a_traceback_keeps_its_lines() -> None:
    shown = _printed("failed", error="no")
    assert "\nTraceback (most recent call last):\n  File " in shown


def test_text_that_is_not_ascii_stays() -> None:
    assert "கரு é 🎉" in _printed("கரு é 🎉")
