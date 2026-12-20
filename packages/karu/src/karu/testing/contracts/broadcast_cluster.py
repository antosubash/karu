"""Contracts for presence rosters and sequenced history/resume across broadcast nodes."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable, Sequence
from typing import Any

from karu.reverb import (
    RESUME_FAILED,
    SUBSCRIPTION_SUCCEEDED,
    ChannelHub,
    ChannelMember,
    subscribe_and_reply,
)

__all__ = ["contract_broadcast_history", "contract_broadcast_presence"]

_ADDED = "karu_internal:member_added"
_REMOVED = "karu_internal:member_removed"


class _Recorder:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.frames.append(payload)

    def events(self, name: str) -> list[Any]:
        return [f.get("data") for f in self.frames if f.get("event") == name]


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(f"broadcast cluster contract: {message}")


async def _until(hubs: Sequence[ChannelHub], predicate: Callable[[], bool], timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        for hub in hubs:
            await hub.flush()
        if predicate():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.01)


async def _quiet(hubs: Sequence[ChannelHub]) -> None:
    await asyncio.sleep(0.15)
    for hub in hubs:
        await hub.flush()


def _ids(members: list[ChannelMember]) -> list[str]:
    return sorted(m.id for m in members)


async def contract_broadcast_presence(nodes: Sequence[ChannelHub], *, timeout: float = 3.0) -> None:
    """Rosters and member events must span ``nodes`` (hubs sharing one presence backend).

    Pass two hubs of a clustered driver (redis) with their listeners started, or a single
    hub for per-process drivers. Checks: rosters agree on every node, ``member_added`` /
    ``member_removed`` reach sockets on other nodes once, and a user with several sockets
    (even on different nodes) is one member that leaves only with its last socket.
    """
    hubs = list(nodes)
    _check(bool(hubs), "no nodes given")
    first, second = hubs[0], hubs[-1]
    channel = f"presence-contract.{secrets.token_hex(4)}"
    w1, w2, w3 = _Recorder(), _Recorder(), _Recorder()
    for hub, ws in ((first, w1), (second, w2), (second, w3)):
        hub.connect(ws).presence_events = True
    try:
        roster = await first.join(channel, w1, ChannelMember("1", {"name": "ada"}))
        _check(_ids(roster) == ["1"], f"first roster: {_ids(roster)}")
        roster = await second.join(channel, w2, ChannelMember("2", {"name": "linus"}))
        _check(_ids(roster) == ["1", "2"], f"roster across nodes: {_ids(roster)}")
        ok = await _until(hubs, lambda: len(w1.events(_ADDED)) >= 1, timeout)
        _check(ok and w1.events(_ADDED) == [{"id": "2", "info": {"name": "linus"}}], "added")
        _check(w2.events(_ADDED) == [], "joining socket received its own member_added")

        await second.join(channel, w3, ChannelMember("1", {"name": "ada"}))
        await _quiet(hubs)
        _check(w2.events(_ADDED) == [], "a second socket of a present user was announced")
        for hub in hubs:
            _check(_ids(await hub.roster(channel)) == ["1", "2"], "duplicate member in roster")

        second.unsubscribe(channel, w3)
        await _quiet(hubs)
        _check(w2.events(_REMOVED) == [], "member_removed while another socket remains")
        first.unsubscribe(channel, w1)
        ok = await _until(hubs, lambda: len(w2.events(_REMOVED)) >= 1, timeout)
        _check(ok and w2.events(_REMOVED) == [{"id": "1", "info": {"name": "ada"}}], "removed")
        for hub in hubs:
            _check(_ids(await hub.roster(channel)) == ["2"], "roster after leave")
    finally:
        for hub, ws in ((first, w1), (second, w2), (second, w3)):
            hub.disconnect(ws)
        for hub in hubs:
            await hub.flush()


async def contract_broadcast_history(
    driver: Any, hub: ChannelHub, *, size: int, timeout: float = 3.0
) -> None:
    """A driver with history ``size`` sequences frames gap-free and resumes ``since_seq``.

    ``hub.history`` must be set (``BROADCAST_HISTORY`` > 0); the listener must be started.
    """
    from karu.broadcast.contracts import BroadcastMessage

    _check(hub.history is not None, "hub has no history backend")
    channel = f"contract.history.{secrets.token_hex(4)}"
    live, resumed, late = _Recorder(), _Recorder(), _Recorder()
    try:
        await subscribe_and_reply(hub, hub.connect(live), channel, member=None)
        ok = await _until([hub], lambda: bool(live.events(SUBSCRIPTION_SUCCEEDED)), timeout)
        base = live.events(SUBSCRIPTION_SUCCEEDED)[0]["seq"] if ok else -1
        _check(base == 0, f"fresh channel should start at seq 0, got {base}")
        for n in range(1, 4):
            await driver.publish(BroadcastMessage((channel,), "Tick", {"n": n}))
        ok = await _until([hub], lambda: len(live.events("Tick")) >= 3, timeout)
        seqs = [f.get("seq") for f in live.frames if f.get("event") == "Tick"]
        _check(ok and seqs == [1, 2, 3], f"sequence numbers not contiguous: {seqs}")

        await subscribe_and_reply(hub, hub.connect(resumed), channel, member=None, since_seq=1)
        await driver.publish(BroadcastMessage((channel,), "Tick", {"n": 4}))
        ok = await _until([hub], lambda: len(resumed.events("Tick")) >= 3, timeout)
        await _quiet([hub])
        got = [(f.get("event"), f.get("seq")) for f in resumed.frames]
        want = [(SUBSCRIPTION_SUCCEEDED, None), ("Tick", 2), ("Tick", 3), ("Tick", 4)]
        _check(ok and got == want, f"resume replay: {got}")
        _check(resumed.events(SUBSCRIPTION_SUCCEEDED)[0]["seq"] == 3, "baseline seq")

        for n in range(size + 1):
            await driver.publish(BroadcastMessage((channel,), "Tick", {"n": 5 + n}))
        await _until([hub], lambda: len(live.events("Tick")) >= size + 5, timeout)
        await subscribe_and_reply(hub, hub.connect(late), channel, member=None, since_seq=2)
        ok = await _until([hub], lambda: bool(late.events(RESUME_FAILED)), timeout)
        _check(ok, "trimmed history did not signal resume_failed")
        failed = late.events(RESUME_FAILED)[0]
        _check(failed["since_seq"] == 2 and failed["reason"] == "history_gap", f"{failed}")
        _check(late.events("Tick") == [], "gap resume replayed partial history")
    finally:
        for ws in (live, resumed, late):
            hub.disconnect(ws)
