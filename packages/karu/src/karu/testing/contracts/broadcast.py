"""Reusable contract every broadcast driver must pass (local, redis, and custom drivers)."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from karu.broadcast.contracts import BroadcastMessage
from karu.reverb import Access, ChannelHub
from karu.testing.contracts._helpers import FrameRecorder, until
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_broadcast_driver"]


def _plain(frame: dict[str, Any]) -> dict[str, Any]:
    """A frame without its optional ``seq`` (drivers with history add one)."""
    return {k: v for k, v in frame.items() if k != "seq"}


async def _check_end_access(driver: Any, other: ChannelHub | None, timeout: float) -> None:
    if other is None:
        await driver.end_access("contract-user", None)
        return
    ws = FrameRecorder()
    other.subscribe("contract.a", ws, access=Access("contract-user", other.ended.now()))
    other.subscribe("contract.b", ws)
    await driver.end_access("contract-user", "contract.a")
    ok = await until([other], lambda: other.connection_count("contract.a") == 0, timeout)
    check(ok and other.connection_count("contract.b") == 1, "user not removed from the channel")
    await driver.end_access("contract-user", None)
    ok = await until([other], lambda: other.connection(ws) is None, timeout)
    check(ok, "user not disconnected on the other node")


async def contract_broadcast_driver(
    driver: Any,
    hub: ChannelHub,
    *,
    delivers: bool = True,
    other_node: ChannelHub | None = None,
    timeout: float = 3.0,
) -> None:
    """Exercise ``driver.publish`` against ``hub`` subscribers.

    With ``delivers=True`` (local, redis) every subscriber of each channel receives the
    ``{channel, event, data}`` frame (plus ``seq`` with history) exactly once and in publish
    order with strictly increasing ``seq`` values, ``except_socket`` is
    excluded, and other channels are untouched. With ``delivers=False`` (log, null) publishing
    must succeed and deliver nothing.

    Pass the hub of a second node, with its listener started, as ``other_node`` for a driver that
    spans nodes: ``driver.end_access`` must reach it.
    """
    start = getattr(driver, "start", None)
    if callable(start):
        outcome = start()
        if inspect.isawaitable(outcome):
            await outcome
    a, b, c = FrameRecorder(), FrameRecorder(), FrameRecorder()
    for ws, channel in ((a, "contract.room"), (b, "contract.room"), (c, "contract.other")):
        hub.subscribe(channel, ws)
    sid_a = hub.socket_id(a)
    check(sid_a is not None, "hub did not assign a socket id")
    try:
        await _check_end_access(driver, other_node, timeout)
        await driver.publish(BroadcastMessage(("contract.room",), "Ping", {"n": 1}))
        if not delivers:
            await asyncio.sleep(0.05)
            await hub.flush()
            check(not (a.frames or b.frames or c.frames), "non-delivering driver delivered")
            return
        frame = {"channel": "contract.room", "event": "Ping", "data": {"n": 1}}
        ok = await until([hub], lambda: len(a.frames) >= 1 and len(b.frames) >= 1, timeout)
        got = [_plain(f) for f in (*a.frames, *b.frames)]
        check(ok and got == [frame, frame], f"fan-out: {a.frames}")
        check(c.frames == [], "message leaked to another channel")

        await driver.publish(
            BroadcastMessage(("contract.room",), "Ping", {"n": 2}, except_socket=sid_a)
        )
        ok = await until([hub], lambda: len(b.frames) >= 2, timeout)
        check(ok and len(a.frames) == 1, "except_socket was not excluded")

        both = BroadcastMessage(("contract.room", "contract.other"), "Multi", {"n": 3})
        await driver.publish(both)
        ok = await until([hub], lambda: len(c.frames) >= 1 and len(a.frames) >= 2, timeout)
        check(ok and c.frames[0]["event"] == "Multi", "multi-channel publish not delivered")

        await driver.publish(BroadcastMessage(("contract.nobody",), "Void", {}))
        for n in range(4, 9):
            await driver.publish(BroadcastMessage(("contract.room",), "Seq", {"n": n}))
        ok = await until([hub], lambda: len(a.frames) >= 7, timeout)
        seq = [f["data"]["n"] for f in a.frames if f["event"] == "Seq"]
        check(ok and seq == [4, 5, 6, 7, 8], f"publish order not preserved: {seq}")
        numbered = [f["seq"] for f in a.frames if "seq" in f]
        check(numbered == sorted(set(numbered)), f"seq not strictly increasing: {numbered}")
    finally:
        for ws in (a, b, c):
            hub.disconnect(ws)
