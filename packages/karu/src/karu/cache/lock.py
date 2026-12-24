"""Atomic cache lock helper built on LockStore."""

from __future__ import annotations

import asyncio
import math
import secrets
import time
from types import TracebackType

from karu.cache.store import LockStore, LockTimeoutError

__all__ = ["AtomicLock"]


class AtomicLock:
    """Owner-checked atomic lock with async context manager and polling block()."""

    __slots__ = ("_name", "_owner", "_seconds", "_store")

    def __init__(
        self,
        store: LockStore,
        name: str,
        seconds: float = 10.0,
        owner: str | None = None,
    ) -> None:
        self._store = store
        self._name = name
        self._seconds = float(seconds)
        if not 0 < self._seconds < math.inf:
            raise ValueError(f"Lock seconds must be positive and finite, got {seconds!r}.")
        self._owner = owner if owner is not None else secrets.token_hex(16)

    @property
    def name(self) -> str:
        return self._name

    @property
    def owner(self) -> str:
        return self._owner

    @property
    def seconds(self) -> float:
        return self._seconds

    async def acquire(self) -> bool:
        """Attempt to acquire the lock once."""
        return await self._store.acquire_lock(self._name, self._owner, self._seconds)

    async def release(self) -> bool:
        """Release the lock only if still held by this owner."""
        return await self._store.release_lock(self._name, self._owner)

    async def force_release(self) -> None:
        """Forcefully delete the lock regardless of owner."""
        await self._store.force_release_lock(self._name)

    async def block(self, timeout: float, poll_interval: float = 0.02) -> bool:
        """Poll until the lock is acquired or timeout expires (raising LockTimeoutError)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        step = max(0.001, float(poll_interval))
        while True:
            if await self.acquire():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LockTimeoutError(f"Could not acquire lock {self._name!r} within {timeout}s.")
            await asyncio.sleep(min(step, remaining))

    async def __aenter__(self) -> AtomicLock:
        if not await self.acquire():
            raise LockTimeoutError(f"Could not acquire lock {self._name!r}.")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.release()
