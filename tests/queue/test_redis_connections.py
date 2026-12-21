"""NEW-11: declare extra Redis queue connections by name; uses the App pool, closed on shutdown."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from karu import App, Options, Registrar, StartupError
from karu.config import Env
from karu.queue import RedisDriver, Worker, job
from karu.testing.services import require_redis

SEEN: list[str] = []


@job(name="r3.audit")
@dataclass
class Audit:
    token: str

    async def handle(self) -> None:
        SEEN.append(self.token)


def _env(redis_url: str = "redis://127.0.0.1:6379/11", **extra: str) -> Env:
    return Env({"QUEUE_DRIVER": "sync", "REDIS_URL": redis_url, **extra})


def test_declared_by_redis_name_validates_at_boot() -> None:
    def bad_driver(r: Registrar) -> None:
        r.queue_connection("x", driver="kafka")

    with pytest.raises(StartupError, match="unsupported driver 'kafka'"):
        App(Options(env=_env(), register=bad_driver))

    def bad_prefix(r: Registrar) -> None:
        r.queue_connection("x", prefix="no spaces!")

    with pytest.raises(StartupError, match="prefix"):
        App(Options(env=_env(), register=bad_prefix))

    def unknown(r: Registrar) -> None:
        r.queue_connection("x", redis="nope")

    with pytest.raises(StartupError, match=r"'nope'.*not configured"):
        App(Options(env=_env(), register=unknown))


async def test_declared_connection_uses_app_pool_and_closes_with_app() -> None:
    redis_url = require_redis()
    prefix = f"r3aud{uuid.uuid4().hex[:6]}:"

    def reg(r: Registrar) -> None:
        r.jobs(Audit)
        r.queue_connection("audit", driver="redis", redis="default", prefix=prefix)

    app = App(Options(env=_env(redis_url), register=reg))
    async with app:
        async with app.scope():
            drv = app.queue.use("audit")
            assert isinstance(drv, RedisDriver) and drv.prefix == prefix
            assert drv.client is app.redis.from_("default")  # the app's bounded pool
            await app.queue.dispatch(Audit("a1"), connection="audit")
            assert await Worker(app.queue, connection="audit", stop_when_empty=True).run() >= 1
        assert SEEN == ["a1"]
        conns = app.redis
        closed: list[bool] = []
        real_close = conns.close

        async def _spy() -> None:
            closed.append(True)
            await real_close()

        conns.close = _spy
    assert closed == [True]  # the declared connection's client is closed with the App's pool


def test_instance_form_still_works() -> None:
    sentinel: Any = object()
    app = App(Options(env=_env(), register=lambda r: r.queue_connection("legacy", sentinel)))
    assert vars(app)["_queue_connections"]["legacy"] is sentinel
