"""Contract suite for atomic fixed-window counters (``increment_window``) and RateLimiter."""

from __future__ import annotations

import asyncio
from typing import Any

from karu.rate.limiter import RateLimiter
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_atomic_window_counter"]


async def contract_atomic_window_counter(store: Any, *, concurrency: int = 60) -> None:
    """N concurrent hits yield exactly N distinct counts and a consistent window.

    Verifies ``increment_window``, ``RateLimiter.hit/attempt/check/remaining/clear`` agree, and
    that ``attempt`` admits exactly ``max_attempts`` of ``concurrency`` racing callers.
    """
    counts_and_resets = await asyncio.gather(
        *(store.increment_window("contract:win", ttl=30) for _ in range(concurrency))
    )
    counts = sorted(c for c, _ in counts_and_resets)
    check(counts == list(range(1, concurrency + 1)), "counts == list(range(1, concurrency + 1))")
    check(
        len({round(r, 3) for _, r in counts_and_resets}) == 1,
        "len({round(r, 3) for _, r in counts_and_resets}) == 1",
    )
    raw = await store.get("contract:win")
    check(raw["count"] == concurrency, 'raw["count"] == concurrency')
    check(raw["reset_at"] > 0, 'raw["reset_at"] > 0')

    limiter = RateLimiter(store)
    await limiter.clear("contract:rl")
    max_attempts = concurrency // 2
    quotas = await asyncio.gather(
        *(limiter.attempt("contract:rl", max_attempts, 30) for _ in range(concurrency))
    )
    check(
        sum(q.allowed for q in quotas) == max_attempts,
        "sum(q.allowed for q in quotas) == max_attempts",
    )
    check(
        await limiter.remaining("contract:rl", max_attempts) == 0,
        'await limiter.remaining("contract:rl", max_attempts) == 0',
    )
    check(
        not (await limiter.check("contract:rl", max_attempts, 30)).allowed,
        'not (await limiter.check("contract:rl", max_attempts, 30)).allowed',
    )
    await limiter.clear("contract:rl")
    check(
        await limiter.remaining("contract:rl", max_attempts) == max_attempts,
        'await limiter.remaining("contract:rl", max_attempts) == max_attempts',
    )

    hits = await asyncio.gather(*(limiter.hit("contract:hits", 30) for _ in range(concurrency)))
    check(
        sorted(hits) == list(range(1, concurrency + 1)),
        "sorted(hits) == list(range(1, concurrency + 1))",
    )
    await store.forget("contract:win")
    await limiter.clear("contract:hits")
