"""Regression tests: karu.broadcast (BroadcastsOn events, drivers, queueing, to_others, fake)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu.broadcast import (
    BroadcastJob,
    BroadcastMessage,
    BroadcastsOn,
    Channel,
    LocalDriver,
    PresenceChannel,
    PrivateChannel,
    RedisDriver,
    broadcast,
    channel_name,
    send,
    to_others,
)
from karu.config.env import read_testing_env
from karu.event import dispatch
from karu.reverb import ChannelHub
from karu.routing import Router
from karu.testing import TestClient, fake_broadcast
from karu.testing.contracts import contract_broadcast_driver
from karu.testing.contracts._helpers import FrameRecorder
from karu.testing.services import require_redis
from karu.web import json_response
from karu.web.request import Request
from karu.web.response import Response

_DUMMY_REDIS_URL = "redis://127.0.0.1:6379/0"


@dataclass
class CardMoved:
    board_id: int
    card_id: int

    def broadcast_on(self) -> list[Any]:
        return [PrivateChannel(f"board.{self.board_id}")]


@dataclass
class CardArchived:
    card_id: int
    secret_note: str = "internal"
    broadcast_queued: ClassVar[bool] = True

    def broadcast_on(self) -> str:
        return "cards"

    def broadcast_as(self) -> str:
        return "card.archived"

    def broadcast_with(self) -> dict[str, Any]:
        return {"id": self.card_id}


@dataclass
class Skipped:
    def broadcast_on(self) -> list[str]:
        return ["x"]

    def broadcast_when(self) -> bool:
        return False


def _app(extra: dict[str, str] | None = None, **opts: Any) -> App:
    return App(Options(env=read_testing_env(extra or {}), **opts))


def test_channels_and_protocol() -> None:
    assert str(Channel("news")) == "news"
    assert str(PrivateChannel("orders.1")) == "private-orders.1"
    assert str(PresenceChannel("room.1")) == "presence-room.1"
    assert channel_name(PrivateChannel("a")) == "private-a"
    for bad in ("", "a:b", "a b", "x" * 201):
        with pytest.raises(ValueError, match="Invalid broadcast channel"):
            channel_name(bad)
    assert isinstance(CardMoved(1, 2), BroadcastsOn)
    assert not isinstance(object(), BroadcastsOn)


async def test_dispatching_a_broadcasts_on_event_delivers_to_local_hub() -> None:
    app = _app()
    sock = FrameRecorder()
    app.reverb.subscribe("private-board.7", sock)
    async with app, app.scope():
        await dispatch(CardMoved(7, 3))
        await dispatch(Skipped())
        await app.reverb.flush()
    assert sock.frames == [
        {"channel": "private-board.7", "event": "CardMoved", "data": {"board_id": 7, "card_id": 3}}
    ]


async def test_queued_broadcast_goes_through_queue_and_sync_one_does_not() -> None:
    app = _app({"QUEUE_DRIVER": "memory", "BROADCAST_DRIVER": "null"})
    async with TestClient(app) as client:
        with client.fake_queue() as queue:
            async with client.scope():
                await dispatch(CardArchived(5))
                await dispatch(CardMoved(1, 1))
        jobs = queue.pushed()
        assert [type(job) for job in jobs] == [BroadcastJob]
        queue.assert_pushed(BroadcastJob)
        assert jobs[0].channels == ["cards"]
        assert jobs[0].event == "card.archived"
        assert jobs[0].data == {"id": 5}


async def test_queued_broadcast_job_publishes_when_worked() -> None:
    app = _app({"QUEUE_DRIVER": "sync"})
    sock = FrameRecorder()
    app.reverb.subscribe("cards", sock)
    async with app, app.scope():
        await dispatch(CardArchived(9))
        await app.reverb.flush()
    assert sock.frames == [{"channel": "cards", "event": "card.archived", "data": {"id": 9}}]


async def test_local_driver_with_cross_process_queue_defers_in_process() -> None:
    app = _app({"QUEUE_DRIVER": "redis", "REDIS_URL": _DUMMY_REDIS_URL})
    sock = FrameRecorder()
    app.reverb.subscribe("cards", sock)
    async with app, app.scope():
        await dispatch(CardArchived(4))
    await app.wait_background(2.0)
    await app.reverb.flush()
    assert [f["data"] for f in sock.frames] == [{"id": 4}]


async def test_to_others_excludes_x_socket_id_sender_from_http_handlers() -> None:
    async def move(request: Request) -> Response:
        with to_others():
            await dispatch(CardMoved(1, int(request.path_value("card"))))
        await broadcast(CardMoved(1, 100), to_others=True)
        await send("private-board.1", "plain", {"ok": True})
        return json_response({"ok": True})

    def web(router: Router) -> None:
        router.post("/cards/{card}/move", move)

    async with TestClient(Options(routes=Routes(bare=web))) as client:
        hub = client.app.reverb
        sender, other = FrameRecorder(), FrameRecorder()
        hub.subscribe("private-board.1", sender)
        hub.subscribe("private-board.1", other)
        sid = hub.socket_id(sender)
        assert sid is not None
        resp = await client.post("/cards/3/move", headers={"X-Socket-ID": sid})
        resp.assert_ok()
        await hub.flush()
        assert [f["event"] for f in sender.frames] == ["plain"]
        assert [f["data"].get("card_id") for f in other.frames] == [3, 100, None]

        # A malformed header excludes nobody instead of failing the request.
        sender.frames.clear()
        (await client.post("/cards/4/move", headers={"X-Socket-ID": "evil:1"})).assert_ok()
        await hub.flush()
        assert len(sender.frames) == 3


async def test_fake_broadcast_assertions() -> None:
    app = _app()
    async with TestClient(app) as client:
        with fake_broadcast(client) as fake:
            fake.assert_nothing_broadcast()
            async with client.scope():
                await dispatch(CardMoved(2, 8))
                await dispatch(CardArchived(1))
                await send(["a", "b"], "adhoc", {"n": 1})
            fake.assert_broadcast(CardMoved, on="private-board.2", times=1)
            fake.assert_broadcast(CardMoved, where=lambda m: m.data["card_id"] == 8)
            fake.assert_broadcast("card.archived", queued=True)
            fake.assert_broadcast_on(PrivateChannel("board.2"), CardMoved)
            fake.assert_broadcast_on("b", "adhoc")
            fake.assert_not_broadcast(Skipped)
            fake.assert_not_broadcast(CardMoved, on="private-board.3")
            with pytest.raises(AssertionError):
                fake.assert_nothing_broadcast()
            with pytest.raises(AssertionError):
                fake.assert_broadcast(CardMoved, times=2)
            with pytest.raises(AssertionError):
                fake.assert_broadcast_on("nowhere")
        assert app.broadcaster.swap_recorder(None) is None  # restored on exit
        with client.fake_broadcast() as fake2:
            pass
        fake2.assert_nothing_broadcast()


async def test_broadcast_payload_is_fail_closed_json() -> None:
    @dataclass
    class Leaky:
        token: SecretStr

        def broadcast_on(self) -> list[str]:
            return ["x"]

    app = _app()
    async with app, app.scope():
        with pytest.raises(TypeError):
            await dispatch(Leaky(SecretStr("s3cr3t")))


async def test_log_and_null_drivers_and_boot_validation() -> None:
    logged: list[tuple[str, dict[str, Any]]] = []
    app = _app({"BROADCAST_DRIVER": "log"})
    assert app.broadcaster.driver.name == "log"
    sink: Any = app.broadcaster.driver
    sink._logger = type("L", (), {"info": lambda _s, e, **kw: logged.append((e, kw))})()
    async with app, app.scope():
        await dispatch(CardMoved(1, 2))
    assert logged and logged[0][0] == "broadcast.published"
    assert logged[0][1]["channels"] == ["private-board.1"]
    assert _app({"BROADCAST_DRIVER": "null"}).broadcaster.driver.name == "null"

    with pytest.raises(StartupError, match="Unsupported BROADCAST_DRIVER"):
        _app({"BROADCAST_DRIVER": "pusher"})
    with pytest.raises(StartupError, match="only reaches sockets in its own process"):
        _app({"BROADCAST_DRIVER": "local", "SERVER_WORKERS": "4"})
    with pytest.raises(StartupError, match="only reaches sockets in its own process"):
        _app(
            {"WEB_CONCURRENCY": "2"},
            register=lambda r: r.channel("private-board.{board}", lambda _ws, board: True),
        )
    with pytest.raises(StartupError, match="Redis connection 'default' is not configured"):
        _app({"BROADCAST_DRIVER": "redis"})
    from dataclasses import replace

    with pytest.raises(StartupError, match="BROADCAST_PREFIX"):
        _app(
            {"BROADCAST_DRIVER": "redis", "REDIS_URL": _DUMMY_REDIS_URL},
            configure=lambda cfg, _: replace(cfg, broadcast=replace(cfg.broadcast, prefix="a b")),
        )
    ok = _app({"BROADCAST_DRIVER": "redis", "REDIS_URL": _DUMMY_REDIS_URL, "SERVER_WORKERS": "4"})
    assert isinstance(ok.broadcaster.driver, RedisDriver)
    assert ok.config.server.workers == 4


async def test_several_workers_start_without_a_driver_and_refuse_to_publish() -> None:
    app = _app({"WEB_CONCURRENCY": "4"})
    async with app, app.scope():
        with pytest.raises(RuntimeError, match="BROADCAST_DRIVER is not set"):
            await app.broadcaster.publish("news", "published", {})
        with pytest.raises(RuntimeError, match="BROADCAST_DRIVER is not set"):
            app.reverb.connect(object())


async def test_registrar_channel_registers_hub_authorizers() -> None:
    def register(r: Any) -> None:
        r.channel("private-board.{board}", lambda _ws, board: board == "1")

    app = _app(register=register)
    assert await app.reverb.can_subscribe("private-board.1", object()) is True
    assert await app.reverb.can_subscribe("private-board.2", object()) is False
    with pytest.raises(StartupError, match="channel"):
        _app(register=lambda r: r.channel("  ", lambda: True))


async def test_local_driver_passes_broadcast_contract() -> None:
    hub = ChannelHub()
    await contract_broadcast_driver(LocalDriver(hub), hub)
    app = _app({"BROADCAST_DRIVER": "null"})
    await contract_broadcast_driver(app.broadcaster.driver, app.reverb, delivers=False)


async def test_redis_driver_passes_broadcast_contract() -> None:
    app = _app({"REDIS_URL": require_redis()})
    async with app:
        hub = ChannelHub()
        driver = RedisDriver(lambda: app.redis.from_(), hub, channel=f"karu_bc_test:{id(hub)}")
        other = RedisDriver(lambda: app.redis.from_(), ChannelHub(), channel=driver.channel)
        try:
            await other.start()
            await contract_broadcast_driver(driver, hub, other_node=other.hub)
            assert driver.listening
        finally:
            await driver.stop()
            await other.stop()


async def test_redis_driver_fans_out_across_nodes() -> None:
    env = {
        "BROADCAST_DRIVER": "redis",
        "REDIS_URL": require_redis(),
        "BROADCAST_PREFIX": "kbc_nodes",
    }
    node_a, node_b, worker = _app(env), _app(env), _app(env)
    on_a, on_b = FrameRecorder(), FrameRecorder()
    async with node_a, node_b, worker:
        await node_a.broadcaster.start()
        await node_b.broadcaster.start()
        node_a.reverb.subscribe("private-board.1", on_a)
        node_b.reverb.subscribe("private-board.1", on_b)
        sid_a = node_a.reverb.socket_id(on_a)
        async with worker.scope():  # e.g. a queue worker with no sockets of its own
            await worker.broadcaster.event(CardMoved(1, 5))
            await worker.broadcaster.publish(
                ["private-board.1"], "skip.a", {"n": 1}, except_socket=sid_a
            )
        for hub, sock, want in ((node_a.reverb, on_a, 1), (node_b.reverb, on_b, 2)):
            for _ in range(300):
                await hub.flush()
                if len(sock.frames) >= want:
                    break
                await asyncio.sleep(0.01)
        assert [f["event"] for f in on_a.frames] == ["CardMoved"]
        assert [f["event"] for f in on_b.frames] == ["CardMoved", "skip.a"]
    driver_a: Any = node_a.broadcaster.driver
    assert not driver_a.listening  # stopped on shutdown


def test_broadcast_message_round_trip() -> None:
    msg = BroadcastMessage(("a", "b"), "evt", {"x": 1}, except_socket="1.2")
    assert BroadcastMessage.from_payload(msg.to_payload()) == msg
    with pytest.raises(ValueError, match="Malformed"):
        BroadcastMessage.from_payload({"channels": "a"})


async def test_broadcast_inside_refresh_database_delivers_without_unawaited_warning() -> None:
    import gc
    import warnings

    from karu.broadcast import broadcast

    app = _app()
    async with TestClient(app) as client:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            async with client.refresh_database():
                with client.fake_broadcast() as fake:
                    await broadcast(CardMoved(3, 9))
                    fake.assert_broadcast(CardMoved, on="private-board.3", times=1)

                    # Nested rolled-back transaction discards cleanly without leaking a coroutine.
                    with pytest.raises(ValueError, match="abort"):
                        async with client.app.db.transaction():
                            await broadcast(CardMoved(4, 10))
                            raise ValueError("abort")
                    fake.assert_not_broadcast(CardMoved, on="private-board.4")
            gc.collect()
        unawaited = [w for w in caught if "was never awaited" in str(w.message)]
        assert not unawaited, f"Leaked unawaited coroutine warnings: {unawaited}"
