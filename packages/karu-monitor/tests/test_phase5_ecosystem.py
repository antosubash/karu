"""Phase 5 tests: testing helpers, /monitor/stream SSE, and karu-admin integration."""

from __future__ import annotations

import json

import pytest
from karu import Options, Routes, db
from karu.auth import ModelUsers
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from karu.web import Request, Response, json_response
from karu_admin import AdminPackage
from karu_admin import anyone as admin_anyone
from sqlalchemy import String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_monitor import (
    MONITOR_N_PLUS_ONE_THRESHOLD,
    MonitorPackage,
)
from karu_monitor.admin import monitor_admin_pages
from karu_monitor.testing import (
    assert_no_exceptions,
    assert_no_n_plus_one,
    assert_no_slow_queries,
    assert_recorded,
)


class _Base(DeclarativeBase):
    pass


class _User(_Base):
    __tablename__ = "phase5_users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password: Mapped[str] = mapped_column(String(200), default="x")
    remember_tok: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)

    def auth_id(self) -> str:
        return str(self.id)

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_tok

    def set_remember_token(self, token: str | None) -> None:
        self.remember_tok = token


async def _up_users(schema: Schema) -> None:
    def _cols(t: Blueprint) -> None:
        t.id()
        t.string("name", length=120)
        t.string("email", length=200)
        t.string("password", length=200)
        t.string("remember_tok", length=200).nullable()

    await schema.create("phase5_users", _cols)


_USERS_MIGRATION = Migration(name="0001_phase5_users", up=_up_users)


def _routes(router: Router) -> None:
    async def ok(request: Request) -> Response:
        return json_response({"ok": True})

    async def n_plus_one(request: Request) -> Response:
        for i in range(4):
            await db.select("SELECT :v AS v", {"v": i})
        return json_response({"ok": True})

    async def boom(request: Request) -> Response:
        raise RuntimeError("phase5 boom")

    router.get("/ok", ok).name("ok")
    router.get("/n-plus-one", n_plus_one).name("n_plus_one")
    router.get("/boom", boom).name("boom")


async def test_monitor_testing_helpers_pass_and_fail() -> None:
    options = Options(
        routes=Routes(web=_routes),
        packages=(MonitorPackage(),),
    )
    async with (
        TestClient(options, env={"APP_ENV": "local"}) as client,
        client.refresh_database(),
    ):
        (await client.get("/ok")).assert_ok()

        await assert_no_n_plus_one()
        await assert_no_exceptions()
        await assert_no_slow_queries()
        reqs = await assert_recorded("request", count=1)
        assert reqs[0].summary == "GET /ok"

        with pytest.raises(AssertionError, match="Expected 2 'request' entries, found 1"):
            await assert_recorded("request", count=2)

        # Trigger N+1
        await client.app.settings.set(MONITOR_N_PLUS_ONE_THRESHOLD, 3)
        client.app.settings.flush_cache()
        (await client.get("/n-plus-one")).assert_ok()

        with pytest.raises(AssertionError, match="Expected no N\\+1 queries"):
            await assert_no_n_plus_one()

        with pytest.raises(AssertionError, match=r"Expected no slow queries > -1\.0ms"):
            await assert_no_slow_queries(over_ms=-1.0)

        # Trigger exception
        (await client.get("/boom")).assert_status(500)
        with pytest.raises(AssertionError, match="Expected no recorded exceptions"):
            await assert_no_exceptions()


async def test_monitor_sse_stream_cursor_and_filter() -> None:
    options = Options(
        routes=Routes(web=_routes),
        packages=(MonitorPackage(),),
    )
    async with (
        TestClient(options, env={"APP_ENV": "local"}) as client,
        client.refresh_database(),
    ):
        # Empty DB returns heartbeat comment with no-cache, no-store
        empty_resp = await client.get("/monitor/stream?once=1")
        empty_resp.assert_ok()
        assert "text/event-stream" in empty_resp.headers["content-type"]
        cache_control = empty_resp.headers["cache-control"].lower()
        assert "no-cache" in cache_control
        assert "no-store" in cache_control
        assert ": ping" in empty_resp.text

        (await client.get("/ok")).assert_ok()
        (await client.get("/n-plus-one")).assert_ok()

        # Stream only request entries
        stream_resp = await client.get("/monitor/stream?once=1&type=request")
        stream_resp.assert_ok()
        events = [
            json.loads(line.removeprefix("data: "))
            for line in stream_resp.text.splitlines()
            if line.startswith("data: ")
        ]
        assert len(events) == 2
        assert all(ev["type"] == "request" for ev in events)
        assert events[0]["summary"] == "GET /ok"
        assert events[1]["summary"] == "GET /n-plus-one"

        # Polling with Last-Event-ID after the latest entry yields only ping
        latest_id = events[-1]["id"]
        after_resp = await client.get(
            "/monitor/stream?once=1&type=request",
            headers={"Last-Event-ID": latest_id},
        )
        after_resp.assert_ok()
        assert "data: " not in after_resp.text
        assert ": ping" in after_resp.text

        # New request shows up after cursor
        (await client.get("/ok")).assert_ok()
        next_resp = await client.get(f"/monitor/stream?once=1&type=request&after={latest_id}")
        next_resp.assert_ok()
        next_events = [
            json.loads(line.removeprefix("data: "))
            for line in next_resp.text.splitlines()
            if line.startswith("data: ")
        ]
        assert len(next_events) == 1
        assert next_events[0]["summary"] == "GET /ok"


async def test_monitor_sse_stream_is_fail_closed_outside_local() -> None:
    options = Options(
        routes=Routes(web=_routes),
        packages=(MonitorPackage(),),
    )
    async with (
        TestClient(options, env={"APP_ENV": "production", "APP_DEBUG": "false"}) as client,
        client.refresh_database(),
    ):
        (await client.get("/monitor/stream?once=1")).assert_status(403)


async def test_monitor_admin_pages_integration() -> None:
    options = Options(
        routes=Routes(web=_routes),
        migrations=(_USERS_MIGRATION,),
        users=ModelUsers(_User, remember_token_col="remember_tok"),
        packages=(
            MonitorPackage(),
            AdminPackage(
                pages=monitor_admin_pages(),
                can_enter=admin_anyone,
                can_operate=admin_anyone,
            ),
        ),
    )
    async with (
        TestClient(options, env={"APP_ENV": "local"}) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            user = _User(name="Ada", email="ada@example.com", password="x")
            session.add(user)
        client.acting_as(user)

        (await client.get("/ok")).assert_ok()

        resp = await client.get("/admin/monitor")
        resp.assert_ok()
        assert "Open full Monitor dashboard" in resp.text
        assert 'href="/monitor"' in resp.text
        assert "Recording" in resp.text


async def test_monitor_admin_pages_when_disabled_or_unmounted() -> None:
    disabled_options = Options(
        routes=Routes(web=_routes),
        migrations=(_USERS_MIGRATION,),
        users=ModelUsers(_User, remember_token_col="remember_tok"),
        packages=(
            MonitorPackage(),
            AdminPackage(
                pages=monitor_admin_pages(),
                can_enter=admin_anyone,
                can_operate=admin_anyone,
            ),
        ),
    )
    async with (
        TestClient(
            disabled_options, env={"APP_ENV": "local", "MONITOR_ENABLED": "false"}
        ) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            user = _User(name="Ada", email="ada@example.com", password="x")
            session.add(user)
        client.acting_as(user)

        resp = await client.get("/admin/monitor")
        resp.assert_ok()
        assert "Disabled" in resp.text
        assert 'href="/monitor"' not in resp.text

    unmounted_options = Options(
        routes=Routes(web=_routes),
        migrations=(_USERS_MIGRATION,),
        users=ModelUsers(_User, remember_token_col="remember_tok"),
        packages=(
            AdminPackage(
                pages=monitor_admin_pages(),
                can_enter=admin_anyone,
                can_operate=admin_anyone,
            ),
        ),
    )
    async with (
        TestClient(unmounted_options, env={"APP_ENV": "local"}) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            user = _User(name="Ada", email="ada@example.com", password="x")
            session.add(user)
        client.acting_as(user)

        resp = await client.get("/admin/monitor")
        resp.assert_ok()
        assert "MonitorPackage is not registered" in resp.text
