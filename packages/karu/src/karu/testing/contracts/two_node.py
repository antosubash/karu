"""Cross-node contracts: cache, sessions, settings, schedule, and queues across two Apps."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "contract_cross_node_queue",
    "contract_cross_node_schedule",
    "contract_cross_node_sessions",
    "contract_cross_node_settings",
    "contract_cross_node_shared_state",
]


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


async def contract_cross_node_sessions(node_a: Any, node_b: Any) -> None:
    """Assert session writes, updates, and invalidation are visible across two Apps."""
    from types import SimpleNamespace

    from karu.session._resolve import resolve_session_store

    a, b = _app(node_a), _app(node_b)
    req_a: Any = SimpleNamespace(app=a, scope={})
    req_b: Any = SimpleNamespace(app=b, scope={})
    store_a = resolve_session_store(req_a, a.config.session, a.config.session.cookie)
    store_b = resolve_session_store(req_b, b.config.session, b.config.session.cookie)
    sid = f"sid-{uuid.uuid4().hex}"

    await store_a.write(sid, {"user": "alice", "node": "a"}, 300)
    loaded = await store_b.read(sid)
    _check(loaded == {"user": "alice", "node": "a"}, "session written on A readable on B")

    await store_b.write(sid, {"user": "alice", "node": "b"}, 300)
    loaded_a = await store_a.read(sid)
    _check(loaded_a == {"user": "alice", "node": "b"}, "session updated on B visible on A")

    await store_a.destroy(sid)
    _check(await store_b.read(sid) is None, "session destroyed on A is gone on B")


async def contract_cross_node_settings(
    node_a: Any,
    node_b: Any,
    key: Any,
    value_a: Any,
    value_b: Any,
) -> None:
    """Assert setting writes and resets on one node invalidate the other node immediately."""
    a, b = _app(node_a), _app(node_b)

    # Prime both nodes' local TTL snapshots first.
    async with a.scope():
        await a.settings.get(key)
    async with b.scope():
        await b.settings.get(key)

    async with a.scope():
        await a.settings.set(key, value_a)
    async with b.scope():
        got_b = await b.settings.get(key)
    _check(got_b == value_a, f"setting write on A immediately visible on B (got {got_b!r})")

    async with b.scope():
        await b.settings.set(key, value_b)
    async with a.scope():
        got_a = await a.settings.get(key)
    _check(got_a == value_b, f"setting write on B immediately visible on A (got {got_a!r})")

    async with a.scope():
        await a.settings.reset(key)
    async with b.scope():
        after_reset = await b.settings.get(key)
    default_val = b.settings.definition(key).default
    _check(
        after_reset == default_val,
        f"setting reset on A immediately visible on B (got {after_reset!r}, want {default_val!r})",
    )


async def contract_cross_node_schedule(
    node_a: Any,
    node_b: Any,
    *,
    now: datetime | None = None,
) -> None:
    """Assert an ``on_one_server()`` task runs once when both nodes evaluate the same slot."""
    from karu.schedule._helpers import acquire_schedule_guards

    a, b = _app(node_a), _app(node_b)
    slot = now or datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    task_key = f"contract-once:{uuid.uuid4().hex}"

    class _DummyTask:
        _on_one_server = True
        _overlap = False
        _overlap_ttl = 60.0
        _running = False
        _in_thread = False

    task = _DummyTask()
    (_, skip_a), (_, skip_b) = await asyncio.gather(
        acquire_schedule_guards(a, task, task_key, slot),
        acquire_schedule_guards(b, task, task_key, slot),
    )
    winners = [s for s in (skip_a, skip_b) if s == ""]
    _check(
        len(winners) == 1,
        f"exactly one node wins on_one_server slot (got skip_a={skip_a!r}, skip_b={skip_b!r})",
    )


async def contract_cross_node_queue(
    node_a: Any,
    node_b: Any,
    *,
    queue_name: str | None = None,
    count: int = 8,
) -> None:
    """Assert competing workers across two nodes claim every job exactly once."""
    from karu.queue.contracts import JobEnvelope, now_ts

    a, b = _app(node_a), _app(node_b)
    qname = queue_name or f"contract-q-{uuid.uuid4().hex[:8]}"
    drv_a, drv_b = a.queue.use(), b.queue.use()

    pushed_ids: list[str] = []
    now = now_ts()
    for idx in range(count):
        job_id = f"{qname}-{idx}"
        envelope = JobEnvelope(
            id=job_id,
            job_name="contract.noop",
            payload={"idx": idx},
            queue=qname,
            available_at=now,
            created_at=now,
        )
        await drv_a.push(envelope)
        pushed_ids.append(job_id)

    claimed: list[str] = []

    async def _drain(drv: Any) -> None:
        while True:
            popped = await drv.pop([qname])
            if popped is None:
                return
            token, envelope = popped
            claimed.append(envelope.id)
            await drv.ack(token)

    await asyncio.gather(_drain(drv_a), _drain(drv_b))
    _check(
        sorted(claimed) == sorted(pushed_ids),
        f"competing nodes claimed every job once (pushed={len(pushed_ids)}, "
        f"claimed={len(claimed)})",
    )
