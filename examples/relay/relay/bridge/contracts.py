"""Reusable transport contract, in the style of ``karu.testing.contracts``.

``await contract_bridge_transport(make)`` must pass for every ``Transport``; ``make()``
returns a fresh transport over *shared* state (two calls = two nodes).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from relay.bridge.transport import Frame, Transport

__all__ = ["contract_bridge_transport"]


def require_capability(cond: bool, message: str) -> None:
    """Same contract as ``karu.testing.contracts._helpers.require_capability`` (private)."""
    if not cond:
        raise AssertionError(message)


type MakeTransport = Callable[[], Transport | Awaitable[Transport]]


async def _make(make: MakeTransport) -> Transport:
    out = make()
    return await out if isinstance(out, Awaitable) else out


async def _collect(
    t: Transport, stop: asyncio.Event, sink: list[Frame], ready: asyncio.Event
) -> None:
    stream = t.listen(stop)
    agen = stream.__aiter__()
    first = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0.15)  # let PSUBSCRIBE register before the producer starts
    ready.set()
    try:
        sink.append(await first)
        async for frame in agen:
            sink.append(frame)
    except StopAsyncIteration:
        return


async def contract_bridge_transport(make: MakeTransport, *, channel: str = "contract.room") -> None:
    """Verify ordering, cross-node fan-out, history/resume, presence ops and node registry."""
    a, b = await _make(make), await _make(make)
    stop = asyncio.Event()
    got_a: list[Frame] = []
    got_b: list[Frame] = []
    ready_a, ready_b = asyncio.Event(), asyncio.Event()
    tasks = [
        asyncio.create_task(_collect(a, stop, got_a, ready_a)),
        asyncio.create_task(_collect(b, stop, got_b, ready_b)),
    ]
    await asyncio.wait_for(asyncio.gather(ready_a.wait(), ready_b.wait()), 5)
    try:
        base = await a.last_seq(channel)
        seqs = await asyncio.gather(
            *(x.publish(channel, f"m{i}") for i, x in enumerate([a, b] * 10))
        )
        require_capability(sorted(seqs) == list(range(base + 1, base + 21)), f"seqs {seqs}")
        deadline = asyncio.get_running_loop().time() + 5
        while (len(got_a) < 20 or len(got_b) < 20) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        for got in (got_a, got_b):
            mine = [f for f in got if f[0] == channel]
            require_capability(len(mine) == 20, f"expected 20 frames, got {len(mine)}")
            require_capability(
                [f[1] for f in mine] == sorted(f[1] for f in mine), "per-channel order broken"
            )
        require_capability(await b.last_seq(channel) == base + 20, "last_seq mismatch")
        hist = await b.history(channel, base + 15, 100)
        require_capability([s for s, _ in hist] == list(range(base + 16, base + 21)), "history")
        blobs = {s: blob for _c, s, blob in got_a}
        require_capability(all(blobs[s] == blob for s, blob in hist), "history blob mismatch")

        pch = "presence-" + channel
        await a.presence_add(pch, "n1/c1", '{"id":"u1"}', 100.0)
        await b.presence_add(pch, "n2/c2", '{"id":"u2"}', 100.0)
        await a.presence_touch([(pch, "n1/c1"), (pch, "n1/ghost")], 200.0)
        entries = {k: ts for k, _m, ts in await b.presence_entries(pch)}
        require_capability(entries == {"n1/c1": 200.0, "n2/c2": 100.0}, f"presence {entries}")
        require_capability(pch in await a.presence_channels(), "presence index")
        removed = await asyncio.gather(
            a.presence_remove(pch, "n2/c2"), b.presence_remove(pch, "n2/c2")
        )
        require_capability(sorted(removed) == [False, True], "exactly one remover wins")
        await a.presence_remove(pch, "n1/c1")
        require_capability(await b.presence_entries(pch) == [], "presence cleared")
        require_capability(pch not in await b.presence_channels(), "presence index cleared")

        await a.node_heartbeat("node-a", '{"node":"node-a"}', 1000.0, 5.0)
        await b.node_heartbeat("node-b", '{"node":"node-b"}', 990.0, 5.0)
        live = [n for n, _i, _t in await a.nodes(1000.0, 5.0)]
        require_capability({"node-a"} <= set(live) and "node-b" not in live, f"nodes {live}")
        await a.node_remove("node-a")
        require_capability("node-a" not in [n for n, *_ in await b.nodes(1000.0, 5.0)], "rm")
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        await a.close()
        await b.close()
