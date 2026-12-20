"""Reusable contract every broadcast driver must pass (local, redis, and custom drivers)."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from karu.broadcast.contracts import BroadcastMessage
from karu.reverb import ChannelHub

__all__ = ["contract_broadcast_driver"]


class _Recorder:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.frames.append(payload)


async def _until(hub: ChannelHub, predicate: Callable[[], bool], timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        await hub.flush()
        if predicate():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.01)


def _plain(frame: dict[str, Any]) -> dict[str, Any]:
    """A frame without its optional ``seq`` (drivers with history add one)."""
    return {k: v for k, v in frame.items() if k != "seq"}


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(f"broadcast driver contract: {message}")


async def contract_broadcast_driver(
    driver: Any, hub: ChannelHub, *, delivers: bool = True, timeout: float = 3.0
) -> None:
    """Exercise ``driver.publish`` against ``hub`` subscribers.

    With ``delivers=True`` (local, redis) every subscriber of each channel receives the
    ``{channel, event, data}`` frame (plus ``seq`` with history) exactly once and in publish
    order with strictly increasing ``seq`` values, ``except_socket`` is
    excluded, and other channels are untouched. With ``delivers=False`` (log, null) publishing
    must succeed and deliver nothing.
    """
    start = getattr(driver, "start", None)
    if callable(start):
        outcome = start()
        if inspect.isawaitable(outcome):
            await outcome
    a, b, c = _Recorder(), _Recorder(), _Recorder()
    for ws, channel in ((a, "contract.room"), (b, "contract.room"), (c, "contract.other")):
        hub.subscribe(channel, ws)
    sid_a = hub.socket_id(a)
    _check(sid_a is not None, "hub did not assign a socket id")
    try:
        await driver.publish(BroadcastMessage(("contract.room",), "Ping", {"n": 1}))
        if not delivers:
            await asyncio.sleep(0.05)
            await hub.flush()
            _check(not (a.frames or b.frames or c.frames), "non-delivering driver delivered")
            return
        frame = {"channel": "contract.room", "event": "Ping", "data": {"n": 1}}
        ok = await _until(hub, lambda: len(a.frames) >= 1 and len(b.frames) >= 1, timeout)
        got = [_plain(f) for f in (*a.frames, *b.frames)]
        _check(ok and got == [frame, frame], f"fan-out: {a.frames}")
        _check(c.frames == [], "message leaked to another channel")

        await driver.publish(
            BroadcastMessage(("contract.room",), "Ping", {"n": 2}, except_socket=sid_a)
        )
        ok = await _until(hub, lambda: len(b.frames) >= 2, timeout)
        _check(ok and len(a.frames) == 1, "except_socket was not excluded")

        both = BroadcastMessage(("contract.room", "contract.other"), "Multi", {"n": 3})
        await driver.publish(both)
        ok = await _until(hub, lambda: len(c.frames) >= 1 and len(a.frames) >= 2, timeout)
        _check(ok and c.frames[0]["event"] == "Multi", "multi-channel publish not delivered")

        await driver.publish(BroadcastMessage(("contract.nobody",), "Void", {}))
        for n in range(4, 9):
            await driver.publish(BroadcastMessage(("contract.room",), "Seq", {"n": n}))
        ok = await _until(hub, lambda: len(a.frames) >= 7, timeout)
        seq = [f["data"]["n"] for f in a.frames if f["event"] == "Seq"]
        _check(ok and seq == [4, 5, 6, 7, 8], f"publish order not preserved: {seq}")
        numbered = [f["seq"] for f in a.frames if "seq" in f]
        _check(numbered == sorted(set(numbered)), f"seq not strictly increasing: {numbered}")
    finally:
        for ws in (a, b, c):
            hub.disconnect(ws)
