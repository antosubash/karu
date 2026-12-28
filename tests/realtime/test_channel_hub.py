"""Regression tests: hub fan-out never blocks on a slow socket; sockets carry string ids."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import patch

import pytest

from karu import App, Options
from karu._internal.errors import StartupError
from karu.config.env import read_testing_env
from karu.reverb import (
    SLOW_CONSUMER_CLOSE,
    ChannelHub,
    generate_socket_id,
    is_valid_socket_id,
)
from karu.testing.contracts._helpers import FrameRecorder


class _Fast(FrameRecorder):
    closed_with: int | None = None

    async def close(self, code: int = 1000) -> None:
        self.closed_with = code


class _Stalled(_Fast):
    """A client whose TCP window is full: every send blocks until released."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def send_json(self, payload: Any) -> None:
        await self.release.wait()
        self.frames.append(payload)


async def test_broadcast_is_not_head_of_line_blocked_by_a_stalled_socket() -> None:
    hub = ChannelHub(outbox_size=8)
    slow, fast = _Stalled(), _Fast()
    hub.subscribe("room", slow)
    hub.subscribe("room", fast)

    started = time.perf_counter()
    for n in range(5):
        # Before the fix this awaited slow.send_json and never returned.
        await asyncio.wait_for(hub.broadcast("room", "tick", {"n": n}), timeout=0.5)
    assert time.perf_counter() - started < 0.5
    await asyncio.wait_for(_until(lambda: len(fast.frames) == 5), timeout=1.0)
    assert [f["data"]["n"] for f in fast.frames] == [0, 1, 2, 3, 4]
    assert slow.frames == []
    slow.release.set()
    await hub.flush()
    assert [f["data"]["n"] for f in slow.frames] == [0, 1, 2, 3, 4]


async def _until(predicate: Any) -> None:
    while not predicate():
        await asyncio.sleep(0.005)


async def test_full_outbox_closes_slow_consumer_with_4008_and_others_keep_receiving() -> None:
    hub = ChannelHub(outbox_size=3)
    slow, fast = _Stalled(), _Fast()
    hub.subscribe("room", slow)
    hub.subscribe("room", fast)
    for n in range(10):
        await hub.broadcast("room", "tick", {"n": n})
        await asyncio.sleep(0)  # let the fast writer drain
    await hub.flush()
    assert slow.closed_with == SLOW_CONSUMER_CLOSE == 4008
    assert hub.connection(slow) is None
    assert hub.connection_count("room") == 1
    assert [f["data"]["n"] for f in fast.frames] == list(range(10))


def test_outbox_size_is_configurable_and_validated() -> None:
    from dataclasses import replace

    assert ChannelHub().outbox_size == 1024
    assert ChannelHub(outbox_size=7).outbox_size == 7
    with pytest.raises(ValueError, match="outbox_size"):
        ChannelHub(outbox_size=0)
    app = App(
        Options(
            env=read_testing_env(),
            configure=lambda cfg, _: replace(cfg, broadcast=replace(cfg.broadcast, outbox_size=64)),
        )
    )
    assert app.reverb.outbox_size == 64
    with pytest.raises(StartupError, match="BROADCAST_OUTBOX_SIZE"):
        App(
            Options(
                env=read_testing_env(),
                configure=lambda cfg, _: replace(
                    cfg, broadcast=replace(cfg.broadcast, outbox_size=0)
                ),
            )
        )


async def test_every_connection_gets_a_crypto_random_string_socket_id() -> None:
    hub = ChannelHub()
    a, b = _Fast(), _Fast()
    conn_a, conn_b = hub.connect(a), hub.connect(b)
    assert isinstance(conn_a.socket_id, str) and is_valid_socket_id(conn_a.socket_id)
    assert conn_a.socket_id != conn_b.socket_id
    assert hub.connect(a) is conn_a  # idempotent
    assert hub.socket_id(a) == conn_a.socket_id
    assert hub.connection(conn_b.socket_id) is conn_b
    hub.subscribe("room", a)
    hub.subscribe("room", b)
    # Exclusion by socket id string, without holding the socket object.
    assert await hub.broadcast("room", "evt", 1, except_socket=conn_a.socket_id) == 1
    await hub.flush()
    assert a.frames == [] and len(b.frames) == 1
    with patch("karu.reverb.connection.secrets.randbelow", return_value=7) as rnd:
        assert generate_socket_id() == "7.7"
    assert rnd.call_count == 2
    for bad in ("", "1", "a.b", "1.2.3", "1:2", "1." + "9" * 21, None, 12):
        assert not is_valid_socket_id(bad)
    hub.disconnect(a)
    assert hub.connection(conn_a.socket_id) is None


async def test_dead_socket_is_pruned_by_its_writer() -> None:
    class _Dead(_Fast):
        async def send_json(self, payload: Any) -> None:
            raise RuntimeError("gone")

    hub = ChannelHub()
    dead, ok = _Dead(), _Fast()
    hub.subscribe("a", dead)
    hub.subscribe("b", dead)
    hub.subscribe("a", ok)
    await hub.broadcast("a", "evt", None)
    await hub.flush()
    assert hub.channels() == ["a"]
    assert hub.connection(dead) is None
    assert len(ok.frames) == 1
    await asyncio.sleep(0)
    writers = [t for t in asyncio.all_tasks() if t.get_name().startswith("karu-reverb-writer")]
    assert len(writers) == 1  # the dead socket's writer exited; only ok's remains
    hub.disconnect(ok)
    await asyncio.sleep(0)
    assert all(t.done() for t in writers)
