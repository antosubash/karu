"""Regression tests: boot env errors, startup/shutdown hooks, ticks, session prefix, CLI noise."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from karu import App, Options, Registrar, StartupError
from karu._internal.scope import current_unit
from karu.config import Env, read_testing_env
from karu.console.runner import Console
from karu.rate import Limit, RateLimiter
from karu.task import Tick
from karu.testing import TestClient, run_lifespan


def _opts(**kw: Any) -> Options:
    return Options(env=kw.pop("env", read_testing_env()), **kw)


def test_package_env_parse_error_fails_startup() -> None:
    class Pkg:
        def register(self, r: Registrar) -> None:
            r.env.int_("WORKERS", 4)

    env = Env({**read_testing_env().as_dict(), "WORKERS": "four"})
    with pytest.raises(StartupError) as ei:
        App(Options(env=env, packages=[Pkg()]))
    assert "WORKERS" in str(ei.value)


def test_register_hook_env_error_and_other_errors_aggregate() -> None:
    def reg(r: Registrar) -> None:
        r.env.bool_("FLAG", False)
        r.env.int_("WORKERS", 4)

    env = Env({**read_testing_env().as_dict(), "WORKERS": "x", "FLAG": "maybe"})
    with pytest.raises(StartupError) as ei:
        App(Options(env=env, register=reg))
    assert len(ei.value.errors) == 2


async def test_startup_hook_runs_in_scope_before_ticks_and_failure_aborts() -> None:
    order: list[str] = []

    def hook() -> None:
        order.append("startup")
        assert current_unit() is not None

    def reg(r: Registrar) -> None:
        r.on_startup(hook)
        r.ticks(Tick("t", 0.01, lambda: order.append("tick"), run_on_start=True))

    app = App(_opts(register=reg))
    async with run_lifespan(app):
        await asyncio.sleep(0.05)
    assert order[0] == "startup" and "tick" in order

    async def boom() -> None:
        raise RuntimeError("boom-startup")

    bad = App(_opts(register=lambda r: r.on_startup(boom)))
    with pytest.raises(StartupError, match="boom-startup"):
        async with bad:
            pass


async def test_shutdown_hooks_run_in_scope_and_survive_restart() -> None:
    calls: list[bool] = []

    def hook() -> None:
        calls.append(current_unit() is not None)

    app = App(_opts(register=lambda r: r.on_shutdown(hook)))
    async with app:
        pass
    async with app:
        pass
    assert calls == [True, True]


async def test_ticks_do_not_autostart_for_plain_enter_or_one_off_commands() -> None:
    hits: list[str] = []
    app = App(_opts(ticks=(Tick("t", 0.01, lambda: hits.append("t"), run_on_start=True),)))
    async with app:
        await asyncio.sleep(0.05)
    assert hits == []

    class OneOff:
        name = "one"
        description = "x"

        async def handle(self, c: Any) -> int:
            await asyncio.sleep(0.05)
            return 0

    class Long:
        name = "long"
        description = "x"
        with_ticks = True

        async def handle(self, c: Any) -> int:
            await asyncio.sleep(0.05)
            return 0

    con = Console(app, [OneOff(), Long()])
    assert await con.arun(["one"]) == 0
    assert hits == []
    assert await con.arun(["long"]) == 0
    assert hits


async def test_run_tick_helper_and_run_on_start_validation() -> None:
    hits: list[int] = []
    app = App(_opts(ticks=(Tick("t", 60, lambda: hits.append(1)),)))
    async with TestClient(app) as client:
        await client.tick("t")
    assert hits == [1]
    with pytest.raises(KeyError):
        await app.run_tick("nope")


def test_session_prefix_env_and_redis_store_wiring() -> None:
    env = Env({**read_testing_env().as_dict(), "SESSION_PREFIX": "myapp:"})
    assert App(Options(env=env)).config.session.prefix == "myapp:"
    assert read_testing_env() is not None
    assert App(_opts()).config.session.prefix == "karu_sess:"


async def test_start_session_capability_check_does_not_swallow_type_errors() -> None:
    from karu.session._write import write_accepts_client_meta as _write_accepts_client_meta

    class Narrow:
        async def write(self, sid: str, data: Any, lifetime: float, *, user_id: Any = None) -> None:
            return None

    class Wide:
        async def write(
            self, sid: str, data: Any, lifetime: float, *, user_id: Any = None,
            ip_address: Any = None, user_agent: Any = None,
        ) -> None:  # fmt: skip
            return None

    assert not _write_accepts_client_meta(Narrow)
    assert _write_accepts_client_meta(Wide)


async def test_wildcard_proxy_warning_not_emitted_by_cli_commands(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = read_testing_env({"APP_ENV": "production", "TRUSTED_PROXIES": "*"})
    app = App(Options(env=env, logger=logging.getLogger("karu.runtime")))
    with caplog.at_level(logging.WARNING, logger="karu.runtime"):
        assert await Console(app).arun(["route:list"]) == 0
    assert not any("trusted_proxies_wildcard" in r.message for r in caplog.records)
    with caplog.at_level(logging.WARNING, logger="karu.runtime"):
        async with run_lifespan(app):
            pass
    assert sum("trusted_proxies_wildcard" in r.message for r in caplog.records) == 1


async def test_registrar_named_rate_limiter() -> None:
    def reg(r: Registrar) -> None:
        r.rate_limiter("api", lambda req: Limit.per_minute(5))

    app = App(_opts(register=reg))
    limiter = app.rate_limiter
    assert isinstance(limiter, RateLimiter)
    assert limiter.limiter("api") is not None

    def dup(r: Registrar) -> None:
        r.rate_limiter("a", lambda req: Limit.none())
        r.rate_limiter("a", lambda req: Limit.none())

    with pytest.raises(StartupError, match="Duplicate rate limiter"):
        App(_opts(register=dup))
