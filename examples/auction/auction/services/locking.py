"""Distributed per-auction critical section (Redis atomic lock when configured)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator

from auction.errors import BidRejected
from auction.settings import AuctionSettings
from karu import require_app
from karu.cache import LockTimeoutError


@contextlib.asynccontextmanager
async def auction_lock(auction_id: int) -> AsyncGenerator[None]:
    """Serialize writers of one auction across every process sharing the cache store.

    With ``AUCTION_LOCK_MODE`` in ``both``/``redis`` this takes an owner-checked atomic lock
    (``SET NX PX`` on the Redis cache store); in ``row``/``none`` it is a no-op and the caller
    relies on ``SELECT ... FOR UPDATE`` (or on nothing — the deliberately unsafe control mode).
    """
    app = require_app("auction.lock")
    settings = app.services_of(AuctionSettings)
    if not settings.uses_redis_lock:
        yield
        return
    lock = app.cache.lock(f"bid-lock:{auction_id}", seconds=settings.lock_ttl)
    try:
        await lock.block(settings.lock_wait)
    except LockTimeoutError as exc:
        raise BidRejected("busy", "Auction is busy, retry shortly.", 503) from exc
    try:
        yield
    finally:
        await lock.release()
