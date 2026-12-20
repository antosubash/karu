"""Cross-node contract: cache, atomic counters, locks and rate limits behave across two Apps."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

__all__ = ["contract_cross_node_shared_state"]


def _check(ok: object, what: str) -> None:
    if not ok:
        raise AssertionError(f"cross-node contract violated: {what}")


def _app(node: Any) -> Any:
    return getattr(node, "app", node)


async def contract_cross_node_shared_state(node_a: Any, node_b: Any) -> None:
    """Assert state written through one App is visible/atomic through the other.

    Pass two ``TestClient``/``App`` instances booted by ``karu.testing.two_apps`` against a
    shared store (Redis, or Postgres via ``CACHE_DRIVER=database``). Keys are uuid-namespaced.
    """
    a, b = _app(node_a), _app(node_b)
    ns = f"contract:{uuid.uuid4().hex}"

    # Cache visibility both ways.
    await a.cache.put(f"{ns}:k", {"from": "a"}, 60)
    _check(await b.cache.get(f"{ns}:k") == {"from": "a"}, "cache write on A visible on B")
    await b.cache.put(f"{ns}:k2", "from-b", 60)
    _check(await a.cache.get(f"{ns}:k2") == "from-b", "cache write on B visible on A")

    # Atomic increments from both nodes never lose updates.
    await asyncio.gather(
        *(a.cache.increment(f"{ns}:n") for _ in range(10)),
        *(b.cache.increment(f"{ns}:n") for _ in range(10)),
    )
    _check(int(await a.cache.get(f"{ns}:n")) == 20, "20 concurrent increments across nodes")

    # Lock exclusivity across nodes, then hand-over after release.
    lock_a = a.cache.lock(f"{ns}:lock", 30)
    lock_b = b.cache.lock(f"{ns}:lock", 30)
    _check(await lock_a.acquire(), "A acquires a free lock")
    _check(not await lock_b.acquire(), "B cannot acquire a lock held by A")
    await lock_a.release()
    _check(await lock_b.acquire(), "B acquires the lock after A releases")
    await lock_b.release()

    # Rate limit budget is shared: 3 allowed in total across both nodes.
    key = f"{ns}:rl"
    allowed = [(await node.rate_limiter.attempt(key, 3, 60)).allowed for node in (a, b, a, b, a, b)]
    _check(allowed == [True] * 3 + [False] * 3, f"rate-limit budget shared across nodes: {allowed}")
