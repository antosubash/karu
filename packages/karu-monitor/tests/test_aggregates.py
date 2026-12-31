"""Tests for Phase 2 Pulse-style time-bucketed aggregates, charts, and leaderboards."""

from __future__ import annotations

from datetime import timedelta

from karu import Options, Routes, db
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text

from karu_monitor import (
    MONITOR_AGGREGATES_ENABLED,
    MONITOR_SAMPLE_RATE,
    MonitorPackage,
    window_summary,
)
from karu_monitor.store import list_entries


def _app_routes(router: Router) -> None:
    async def ok_page(_request: Request) -> Response:
        await db.select("SELECT 1 AS ok")
        return text("ok")

    async def fail_page(_request: Request) -> Response:
        raise ValueError("bad_input api_key=secret_xyz")

    router.get("/ok", ok_page).name("ok_page")
    router.get("/fail", fail_page).name("fail_page")


async def test_aggregates_record_even_when_sample_rate_is_zero() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_app_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        async with client.app.scope():
            await client.app.settings.set(MONITOR_SAMPLE_RATE, 0.0)
            client.app.settings.flush_cache()

        (await client.get("/ok")).assert_ok()
        (await client.get("/ok")).assert_ok()
        (await client.get("/fail")).assert_status(500)

        async with client.app.scope():
            # Normal /ok requests were sampled out of detailed entries, only /fail was stored
            reqs = await list_entries("request")
            assert len(reqs) == 1
            assert reqs[0].summary == "GET /fail"

            # Aggregates still tracked ALL 3 requests and the 1 error!
            summary = await window_summary("1h")
            assert summary.total_requests == 3
            assert summary.error_requests == 1
            assert summary.error_rate_pct > 30.0
            assert len(summary.slowest_routes) >= 2
            assert len(summary.slowest_queries) >= 1
            assert len(summary.top_exceptions) == 1
            assert "secret_xyz" not in summary.top_exceptions[0].key

        # Overview renders SVG chart and window switcher for 1h and 24h
        page = await client.get("/monitor?window=24h")
        page.assert_ok().assert_see_text("Request Throughput")
        page.assert_see_text("Slowest Routes (24h)")
        assert "<svg" in page.text


async def test_aggregates_can_be_disabled_pruned_and_cleared() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_app_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/ok")).assert_ok()
        async with client.app.scope():
            assert (await window_summary("1h")).total_requests == 1

        # Disable aggregates at runtime
        async with client.app.scope():
            await client.app.settings.set(MONITOR_AGGREGATES_ENABLED, False)
            client.app.settings.flush_cache()
        (await client.get("/ok")).assert_ok()
        async with client.app.scope():
            assert (await window_summary("1h")).total_requests == 1

        # Travel 8 days forward -> monitor:prune removes expired aggregates (default 7d)
        client.travel(timedelta(days=8))
        assert (await client.command().run("monitor:prune")).exit_code == 0
        async with client.app.scope():
            assert (await window_summary("7d")).total_requests == 0

        # Re-enable, record, and clear
        async with client.app.scope():
            await client.app.settings.set(MONITOR_AGGREGATES_ENABLED, True)
            client.app.settings.flush_cache()
        (await client.get("/ok")).assert_ok()
        assert (await client.command().run("monitor:clear")).exit_code == 0
        async with client.app.scope():
            assert (await window_summary("1h")).total_requests == 0
