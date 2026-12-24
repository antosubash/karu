"""Reusable backend-agnostic contract suites for Karu cache stores and locks."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from karu.cache.lock import AtomicLock
from karu.cache.store import LockTimeoutError, ManyStore
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_cache_lock", "contract_cache_store"]


async def contract_cache_store(store: Any, *, prefix: str = "contract:cache:") -> None:
    """Exercise the core ``Store`` contract: get/put/add/forget/inc/dec/cas/touch/ttl/many/flush."""
    k_val = f"{prefix}val"
    k_add = f"{prefix}add"
    k_num = f"{prefix}num"
    k_ttl = f"{prefix}ttl"
    k_m1 = f"{prefix}m1"
    k_m2 = f"{prefix}m2"
    k_missing = f"{prefix}missing"
    k_flush = f"{prefix}flush"

    all_keys = (k_val, k_add, k_num, k_ttl, k_m1, k_m2, k_missing, k_flush)
    try:
        for key in all_keys:
            await store.forget(key)

        # Missing get and default
        check(await store.get(k_missing) is None, "missing key must return None")
        check(await store.get(k_missing, "fallback") == "fallback", "missing key default mismatch")

        # Put and get across JSON value types
        payload = {"name": "karu", "items": [1, True, None], "nested": {"ok": True}}
        check(await store.put(k_val, payload, ttl=30.0) is True, "put() must return True")
        check(await store.get(k_val) == payload, "get() payload mismatch")
        check(await store.put(k_val, False, ttl=30.0) is True, "put(False) must return True")
        check(await store.get(k_val) is False, "get() must preserve boolean False")

        # Add (insert-only)
        check(await store.add(k_add, "first", ttl=30.0) is True, "add() on absent key must succeed")
        check(
            await store.add(k_add, "second", ttl=30.0) is False,
            "add() on existing key must return False",
        )
        check(await store.get(k_add) == "first", "failed add() must not overwrite value")

        # Forget
        check(await store.forget(k_add) is True, "forget() on existing key must return True")
        check(await store.forget(k_add) is False, "forget() on missing key must return False")
        check(await store.get(k_add) is None, "forgotten key must return None")

        # Increment & decrement
        check(await store.increment(k_num) == 1, "increment() from absent must return 1")
        check(await store.increment(k_num, 4) == 5, "increment(4) must return 5")
        check(await store.decrement(k_num, 2) == 3, "decrement(2) must return 3")
        check(await store.decrement(k_num) == 2, "decrement() must return 2")

        large = 2**52
        check(await store.put(k_num, large, ttl=30.0) is True, "put(large int) must return True")
        check(await store.increment(k_num) == large + 1, "increment() must keep integers exact")
        check(await store.get(k_num) == large + 1, "increment() must store the exact integer")

        # Compare-and-swap compares JSON values, never True with 1 or [] with {}
        await store.put(k_val, {"on": True, "items": []}, ttl=30.0)
        for other in ({"on": 1, "items": []}, {"on": True, "items": {}}, None):
            swapped = await store.compare_and_swap(k_val, other, "wrong", ttl=30.0)
            check(swapped is False, f"compare_and_swap() must not match {other!r}")
        swapped = await store.compare_and_swap(k_val, {"items": (), "on": True}, [1, 2], ttl=30.0)
        check(swapped is True, "compare_and_swap() must match the JSON form of the expected value")
        check(await store.get(k_val) == [1, 2], "compare_and_swap() must store the new value")

        # Touch changes the expiry and nothing else
        # A TTL that must outlive the next call is at least a second, to allow for slow machines.
        exact = {
            "items": [],
            "map": {},
            "id": 1234567890123456789,
            "ratio": 0.1,
            "text": 'a,"e":1,"s":2}',
        }
        await store.put(k_val, exact, ttl=1.0)
        check(await store.touch(k_val, 30.0) is True, "touch() on existing key must return True")
        check(await store.touch(k_missing, 30.0) is False, "touch() on missing key must be False")
        await asyncio.sleep(1.1)
        check(await store.get(k_val) == exact, "touch() must extend the TTL and keep the value")

        # TTL expiration
        check(await store.put(k_ttl, "ephemeral", ttl=30.0) is True, "put(ttl) must return True")
        check(await store.get(k_ttl) == "ephemeral", "TTL key must be readable before expiry")
        await store.forget(k_ttl)
        check(await store.put(k_ttl, "ephemeral", ttl=0.06) is True, "put(ttl) must return True")
        await asyncio.sleep(0.11)
        check(await store.get(k_ttl) is None, "TTL key must expire after ttl seconds")
        check(
            await store.add(k_ttl, "reborn", ttl=30.0) is True,
            "add() must succeed after previous key expired",
        )

        # Batch many / put_many
        if isinstance(store, ManyStore):
            check(
                await store.put_many({k_m1: "one", k_m2: 2}, ttl=30.0) is True,
                "put_many() must return True",
            )
            got = await store.many([k_m1, k_m2, k_missing])
            check(
                got == {k_m1: "one", k_m2: 2, k_missing: None},
                f"many() mismatch: {got!r}",
            )

        # Flush
        check(await store.put(k_flush, "bye", ttl=30.0) is True, "put before flush failed")
        flushed = await store.flush()
        check(isinstance(flushed, int) and flushed >= 0, f"flush() returned {flushed!r}")
        check(await store.get(k_flush) is None, "flush() must clear stored keys")
        check(await store.get(k_val) is None, "flush() must clear earlier keys")
    finally:
        for key in all_keys:
            with suppress(Exception):
                await store.forget(key)


async def contract_cache_lock(store: Any, *, prefix: str = "contract:lock:") -> None:
    """Exercise ``LockStore`` via ``AtomicLock``: acquire, release, block, and owner isolation."""
    name = f"{prefix}resource"
    lock_a = AtomicLock(store, name, seconds=10.0, owner="owner-a")
    lock_b = AtomicLock(store, name, seconds=10.0, owner="owner-b")

    try:
        await lock_a.force_release()

        # Acquire & contention
        check(await lock_a.acquire() is True, "first acquire() must succeed")
        check(await lock_b.acquire() is False, "contended acquire() must return False")

        # Owner isolation
        check(await lock_b.release() is False, "wrong owner must not release lock")
        check(await lock_b.acquire() is False, "lock must remain held after wrong-owner release")
        check(await lock_a.release() is True, "owning release() must return True")
        check(await lock_a.release() is False, "second release() must return False")

        # Re-acquire by other owner
        check(await lock_b.acquire() is True, "acquire() after release must succeed")
        check(await lock_b.release() is True, "release() by second owner must succeed")

        # Blocking wait: timeout when held, then succeed once released
        check(await lock_a.acquire() is True, "re-acquire for block() test failed")
        try:
            await lock_b.block(timeout=0.05, poll_interval=0.01)
            raise AssertionError("block() must raise LockTimeoutError when lock stays held")
        except LockTimeoutError:
            pass

        async def _release_soon() -> None:
            await asyncio.sleep(0.04)
            await lock_a.release()

        releaser = asyncio.create_task(_release_soon())
        try:
            check(
                await lock_b.block(timeout=1.0, poll_interval=0.01) is True,
                "block() must acquire once holder releases",
            )
        finally:
            await releaser
        check(await lock_b.release() is True, "release after block() failed")

        # Force release ignores owner
        check(await lock_a.acquire() is True, "acquire before force_release failed")
        await lock_b.force_release()
        check(await lock_b.acquire() is True, "acquire after force_release must succeed")
        check(await lock_b.release() is True, "cleanup release failed")
    finally:
        with suppress(Exception):
            await lock_a.force_release()
