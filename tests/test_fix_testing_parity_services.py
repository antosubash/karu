"""Live-service skips and the two-node harness + contract."""

from __future__ import annotations

import socket

import pytest

from karu import Options
from karu.testing import AppPair, require_redis, service_reachable, two_apps
from karu.testing.contracts import contract_cross_node_shared_state
from karu.testing.services import is_connection_refused, require_service


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_service_reachable_false_for_closed_port() -> None:
    assert service_reachable(f"redis://127.0.0.1:{_closed_port()}/0") is False


def test_require_service_skips_with_actionable_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARU_TEST_REDIS_URL", f"redis://127.0.0.1:{_closed_port()}/0")
    with pytest.raises(pytest.skip.Exception, match="KARU_TEST_REDIS_URL"):
        require_redis()
    monkeypatch.delenv("KARU_TEST_REDIS_URL")
    with pytest.raises(pytest.skip.Exception, match="KARU_TEST_REDIS_URL"):
        require_service("Redis", "KARU_TEST_REDIS_URL")


def test_is_connection_refused_walks_cause_chain() -> None:
    try:
        try:
            raise ConnectionRefusedError(111, "Connection refused")
        except OSError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert is_connection_refused(outer)
    assert not is_connection_refused(ValueError("nope"))


async def test_two_apps_boot_independent_nodes_with_shared_env(tmp_path_factory) -> None:  # type: ignore[no-untyped-def]
    db = tmp_path_factory.mktemp("two") / "shared.db"
    async with two_apps(Options(), db_url=f"sqlite+aiosqlite:///{db}") as pair:
        assert isinstance(pair, AppPair)
        a, b = pair
        assert a.app is not b.app
        assert a.app.config.database.url.get_secret_value() == (
            b.app.config.database.url.get_secret_value()
        )


async def test_cross_node_contract_over_shared_redis() -> None:
    url = require_redis()
    async with two_apps(Options(), redis_url=url) as (a, b):
        await contract_cross_node_shared_state(a, b)


async def test_cross_node_contract_detects_unshared_memory_cache() -> None:
    async with two_apps(Options()) as (a, b):  # CACHE_DRIVER=memory: each node has its own cache
        with pytest.raises(AssertionError):
            await contract_cross_node_shared_state(a, b)
