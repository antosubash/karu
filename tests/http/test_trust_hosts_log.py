"""A refused host is logged, so that a wrong ``APP_URL`` shows up."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from karu._internal import security_log
from karu.middleware.security import TrustHosts
from karu.web.websocket import check_websocket_hosts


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


def test_a_refused_host_is_logged_once_a_minute(clock: list[float]) -> None:
    trust = TrustHosts(app_url="https://example.com")
    log = _Log()

    assert not trust.admit("10.0.0.7", log)
    assert not trust.admit("10.0.0.8", log)
    assert not trust.admit("10.0.0.9", log)

    assert len(log.lines) == 1
    event, fields = log.lines[0]
    assert event == "http.untrusted_host"
    assert fields["host"] == "10.0.0.7"
    assert fields["refused_since_last_warning"] == 0
    assert "APP_URL" in fields["detail"]
    assert "TrustHosts(hosts=" in fields["detail"]

    clock[0] += 60
    assert not trust.admit("10.0.0.7", log)
    assert len(log.lines) == 2
    assert log.lines[1][1]["refused_since_last_warning"] == 2


@pytest.mark.parametrize(
    "host", ['evil.test"} {"level":"error', "a b", "a\nb", "ümlaut.test", "a" * 300, "example.com/"]
)
def test_text_that_is_no_host_name_is_not_logged(host: str) -> None:
    log = _Log()

    assert not TrustHosts(app_url="https://example.com").admit(host, log)

    assert log.lines[0][1]["host"] == "(not a host name)"


@pytest.mark.parametrize("host", ["other.test", "10.0.0.7", "[::1]", "my_service", "xn--mnchen.de"])
def test_a_host_name_is_logged_as_it_is(host: str) -> None:
    log = _Log()

    TrustHosts(app_url="https://example.com").admit(host, log)

    assert log.lines[0][1]["host"] == host


def test_a_trusted_host_is_not_logged() -> None:
    log = _Log()

    assert TrustHosts(app_url="https://example.com").admit("api.example.com", log)
    assert TrustHosts(app_url="https://example.com", env="local").admit("other.test", log)

    assert log.lines == []


def test_a_refused_websocket_host_is_logged() -> None:
    log = _Log()

    assert not check_websocket_hosts([TrustHosts(app_url="https://example.com")], "other.test", log)

    assert [event for event, _ in log.lines] == ["http.untrusted_host"]
