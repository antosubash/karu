"""What broadcasting does while Redis is down, and in processes without browsers."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import Any

import pytest
from redis.exceptions import ReadOnlyError, ResponseError

from karu import App, Options, Routes
from karu._internal.outage import service_errors
from karu.broadcast import BroadcastMessage, broadcast, disconnect_user, send
from karu.broadcast._outage import OutageLog
from karu.config.env import read_testing_env
from karu.db import DBError
from karu.errors import ServiceUnavailableError
from karu.event import dispatch
from karu.notification.channels import BroadcastNotificationChannel
from karu.rate import RateLimiter, Throttle
from karu.reverb import serve
from karu.routing import Router
from karu.testing import TestClient
from karu.testing.contracts._helpers import FrameRecorder
from karu.web import json_response
from karu.web.request import Request
from karu.web.response import Response

_DOWN = "redis://127.0.0.1:1/0"


@dataclass
class Posted:
    queued: bool = False

    @property
    def broadcast_queued(self) -> bool:
        return self.queued

    def broadcast_on(self) -> str:
        return "news"


@dataclass
class _Principal:
    id: int = 1


async def _ok(_request: Request) -> Response:
    return json_response({"ok": True})


async def test_request_succeeds_when_its_broadcast_cannot_be_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def post(_request: Request) -> Response:
        await dispatch(Posted())
        await dispatch(Posted(queued=True))
        await broadcast(Posted())
        await send("news", "adhoc")
        with pytest.raises(Exception, match="connect"):
            await disconnect_user(_Principal())
        return json_response({"saved": True})

    env = {"BROADCAST_DRIVER": "redis", "QUEUE_DRIVER": "redis", "REDIS_URL": _DOWN}
    options = Options(routes=Routes(bare=lambda r: r.post("/posts", post)))
    async with TestClient(options, env=env) as client:
        reported: list[Any] = []

        async def report(_self: Any, _exc: BaseException, **context: Any) -> None:
            reported.append(context.get("broadcast_event"))

        monkeypatch.setattr(type(client.app.error_reporter), "report", report)
        (await client.post("/posts")).assert_ok()
        assert reported == ["Posted", "Posted", "Posted", "adhoc"]
        # A queue job has to fail, so that it is tried again.
        with pytest.raises(Exception, match="connect"):
            await client.app.broadcaster.publish_message(BroadcastMessage(("news",), "Job"))


async def test_throttled_route_answers_503_while_its_store_is_down() -> None:
    def web(router: Router) -> None:
        router.get("/", _ok).middleware(Throttle(5, 60))

    env = {"CACHE_DRIVER": "redis", "REDIS_URL": _DOWN}
    async with TestClient(Options(routes=Routes(bare=web)), env=env) as client:
        response = await client.get("/")
        response.assert_status(503)
        assert response.headers["retry-after"] == "5"


async def test_broadcast_that_nobody_can_hear_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = App(Options(env=read_testing_env({})))
    async with app, app.scope():
        await send("news", "a")
        await send("news", "b")
    assert [r.message for r in caplog.records if "BROADCAST_DRIVER=redis" in r.message] != []
    assert len([r for r in caplog.records if r.name == "karu.broadcast"]) == 1

    caplog.clear()

    async def post(_request: Request) -> Response:
        await send("news", "a")
        return json_response({"ok": True})

    def web(router: Router) -> None:
        router.post("/", post)
        router.websocket("/ws", lambda ws: serve(ws))

    async with TestClient(Options(routes=Routes(bare=web))) as client:
        (await client.post("/")).assert_ok()
    assert [r for r in caplog.records if r.name == "karu.broadcast"] == []


def test_outage_is_logged_when_it_starts_and_ends(caplog: pytest.LogCaptureFixture) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    outage = OutageLog(logging.getLogger("karu.broadcast"), "The listener")
    outage.worked()
    for _ in range(3):
        outage.failed(RedisConnectionError("refused"))
    outage.worked()
    outage.failed(ValueError("a bug"))
    assert [(r.message, bool(r.exc_info)) for r in caplog.records] == [
        ("The listener can't reach Redis and keeps trying: refused", False),
        ("The listener is connected to Redis again", False),
        ("The listener failed", True),
    ]
    caplog.clear()
    outage.failed(ResponseError("WRONGTYPE"))
    assert caplog.records[0].exc_info


async def test_queued_notification_fails_so_that_it_is_tried_again() -> None:
    env = {"BROADCAST_DRIVER": "redis", "REDIS_URL": _DOWN}
    async with TestClient(Options(), env=env) as client:
        channel = BroadcastNotificationChannel(client.app)
        with pytest.raises(Exception, match="connect"):
            await channel.send_queued({"channels": ["news"], "event": "E", "data": {}})


async def test_queued_notification_is_sent_as_json_that_browsers_can_read() -> None:
    async with TestClient(Options()) as client:
        sock = FrameRecorder()
        client.app.reverb.subscribe("news", sock)
        channel = BroadcastNotificationChannel(client.app)
        await channel.send_queued({"channels": ["news"], "event": "E", "data": {"n": float("nan")}})
        await client.app.reverb.flush()
        assert sock.frames[-1]["data"] == {"n": None}


@pytest.mark.parametrize("error", [ReadOnlyError("READONLY"), DBError("disk is full")])
async def test_broadcast_that_a_service_refuses_is_reported(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_args: Any) -> None:
        raise error

    async with TestClient(Options()) as client:
        reported: list[Exception] = []

        async def report(_self: Any, exc: Exception, **_kwargs: Any) -> None:
            reported.append(exc)

        monkeypatch.setattr(type(client.app.error_reporter), "report", report)
        monkeypatch.setattr(client.app.broadcaster, "publish_message", refuse)
        await client.app.broadcaster.publish("news", "E")
        assert reported == [error]


async def test_queued_broadcast_that_fails_in_a_transaction_undoes_it(tmp_path: Any) -> None:
    env = {"DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/app.db", "QUEUE_DRIVER": "database"}
    env |= {"BROADCAST_DRIVER": "redis", "REDIS_URL": _DOWN}
    async with TestClient(Options(), env=env) as client:
        db = client.app.db
        await db.exec("CREATE TABLE posts (id INTEGER)")
        with pytest.raises(DBError, match="jobs"):
            async with db.transaction():
                await db.exec("INSERT INTO posts VALUES (1)")
                await client.app.broadcaster.event(Posted(queued=True))
        assert await db.scalar("SELECT count(*) FROM posts") == 0


@pytest.mark.parametrize("error", [ResponseError("WRONGTYPE"), DBError("can't connect")])
async def test_limiter_answers_503_when_its_store_fails(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    class _Broken:
        async def increment_window(self, _key: str, *, ttl: float) -> Any:
            raise error

    with pytest.raises(ServiceUnavailableError):
        await RateLimiter(_Broken()).attempt("k", 1, 60)
    assert caplog.records[-1].exc_info


def test_service_errors_without_the_database_and_redis_extras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "karu.db.errors", None)
    monkeypatch.setitem(sys.modules, "redis.exceptions", None)
    assert service_errors() == (OSError,)
