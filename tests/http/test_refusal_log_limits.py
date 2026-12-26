"""Lines that a stranger can cause are written at most once a minute."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest

from karu._internal import security_log
from karu._internal.security_log import LogLimit
from karu.middleware.security import TrustHosts
from karu.session._csrf import _mismatch
from karu.web.websocket import check_websocket_origin


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.lines.append((event, fields))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(security_log, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


async def _refuse(app: Any, limit: LogLimit, origin: str) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    allowed = await check_websocket_origin(
        app, {"origin": origin}, "app.test", is_secure=False, send=send, limit=limit
    )
    assert not allowed
    return sent


async def test_refused_origins_are_logged_once_a_minute(clock: list[float]) -> None:
    log, limit = _Log(), LogLimit()
    app = SimpleNamespace(logger=log, config=None)

    for origin in ("http://a.test", "http://b.test", "http://c.test"):
        sent = await _refuse(app, limit, origin)
        assert sent[0]["code"] == 1008
    clock[0] += 60
    await _refuse(app, limit, "http://d.test")

    assert [event for event, _ in log.lines] == ["websocket.untrusted_origin"] * 2
    assert log.lines[0][1]["origin"] == "http://a.test"
    assert log.lines[1][1]["refused_since_last_warning"] == 2
    assert "BROADCAST_ALLOWED_ORIGINS" in log.lines[1][1]["detail"]


@pytest.mark.parametrize("origin", ['x"} {"level":"error', "http://a b", "http://" + "a" * 400, ""])
async def test_text_that_is_no_origin_is_not_logged(origin: str) -> None:
    log = _Log()

    await _refuse(SimpleNamespace(logger=log, config=None), LogLimit(), origin)

    assert log.lines[0][1]["origin"] == "(not an origin)"


def test_a_logger_of_the_standard_library_takes_the_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    trust = TrustHosts(app_url="https://example.com")

    with caplog.at_level(logging.WARNING):
        assert not trust.admit("other.test", logging.getLogger("tests.hosts"))

    assert "http.untrusted_host" in caplog.text
    assert "other.test" in caplog.text


def test_a_missing_session_cookie_is_logged_once_a_minute(clock: list[float]) -> None:
    log, limit = _Log(), LogLimit()
    request = SimpleNamespace(app=SimpleNamespace(logger=log, config=None), cookies={})

    for _ in range(3):
        assert _mismatch(cast(Any, request), limit).reason == "csrf-session-missing"
    clock[0] += 60
    _mismatch(cast(Any, request), limit)

    assert [event for event, _ in log.lines] == ["csrf.session_cookie_missing"] * 2
    assert log.lines[1][1]["refused_since_last_warning"] == 2
