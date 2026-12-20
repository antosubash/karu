"""Structured logging scope, once/once_for memoization, number formatting and fakes."""

from __future__ import annotations

import io
import json
from pathlib import Path

from pulse_testkit import auth, make_env

from karu import App, number, once, once_for
from karu.config import LogConfig, read_testing_env
from karu.log import create_logger
from karu.testing import TestClient
from pulse.bootstrap import create_options
from pulse.keys import issue_key


async def test_request_log_carries_scoped_attributes(tmp_path: Path) -> None:
    buf = io.StringIO()
    logger = create_logger(LogConfig(channel="stderr", level="INFO", format="json"), stream=buf)
    app = App(create_options(read_testing_env(make_env(tmp_path)), logger=logger))
    async with TestClient(app) as c:
        await app.migrator().run()
        async with app.scope():
            _, key = await issue_key("logs", 100)
        (
            await c.post_json(
                "/api/ingest", {"events": [{"metric": "m", "value": 1}]}, headers=auth(key)
            )
        ).assert_status(202)
    lines = [json.loads(x) for x in buf.getvalue().splitlines() if x.startswith("{")]
    access = next(x for x in lines if x["event"] == "api.request")
    assert access["status"] == 202 and access["route"] == "api.ingest" and access["api_key_id"] == 1
    assert access["request_id"]
    accepted = next(x for x in lines if x["event"] == "ingest.accepted")
    assert (
        accepted["request_id"] == access["request_id"]
    )  # log.with_ in middleware reached the handler
    assert "Bearer" not in buf.getvalue() and key not in buf.getvalue()


async def test_once_and_once_for_memoize_per_unit(client: TestClient) -> None:
    calls: list[str] = []

    @once
    async def expensive() -> int:
        calls.append("once")
        return 1

    @once_for
    async def by_id(i: int) -> int:
        calls.append(f"for:{i}")
        return i * 2

    async with client.app.scope():
        assert [await expensive(), await expensive()] == [1, 1]
        assert [await by_id(2), await by_id(2), await by_id(3)] == [4, 4, 6]
    async with client.app.scope():
        await expensive()  # a new unit recomputes
    assert calls == ["once", "for:2", "for:3", "once"]


def test_number_helpers_used_in_summary() -> None:
    assert number.abbreviate(1_250_000) == "1M"  # default precision 0 truncates
    assert number.format(1234567) == "1,234,567"
    assert number.percentage(12.5) == "13%"
    assert number.file_size(2048) == "2 KB"


async def test_api_key_lookup_is_cached_across_requests(client: TestClient, api_key: str) -> None:
    from pulse.telemetry import RoutingStats

    stats = client.app.services_of(RoutingStats)
    (await client.get("/api/me", headers=auth(api_key))).assert_ok()
    stats.reset()
    for _ in range(3):
        (await client.get("/api/me", headers=auth(api_key))).assert_ok()
    assert stats.snapshot()["primary_reads"] + stats.snapshot()["replica_reads"] == 0
