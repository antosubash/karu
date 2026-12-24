"""Local cache store backends: MemoryStore, FileStore, FailoverStore, DiscardStore."""

from __future__ import annotations

from typing import Any

from karu._internal.protocols import Clock
from karu.cache.file_store import FileStore
from karu.cache.store import (
    BaseEnvelopeStore,
    Envelope,
    decode_envelope,
    encode_envelope,
    make_envelope,
    next_numeric,
    resolve_ttl_expiry,
    values_equal,
)
from karu.cache.stores_extra import DiscardStore, FailoverStore

__all__ = ["DiscardStore", "FailoverStore", "FileStore", "MemoryStore"]


class MemoryStore(BaseEnvelopeStore):
    """In-memory JSON-isolated cache store with clock-aware TTL and atomic locks."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._data: dict[str, bytes] = {}
        self._locks: dict[str, tuple[str, float]] = {}

    async def get_envelope(self, key: str) -> Envelope | None:
        raw = self._data.get(key)
        if raw is None:
            return None
        env = decode_envelope(raw)
        if env.is_expired(self._now()):
            self._data.pop(key, None)
            return None
        return env

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        if ttl is not None and envelope.expires_at is None and envelope.stale_at is None:
            envelope = Envelope(
                value=envelope.value, expires_at=resolve_ttl_expiry(ttl, self._now())
            )
        self._data[key] = encode_envelope(envelope)
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        if await self.get_envelope(key) is not None:
            return False
        self._data[key] = encode_envelope(make_envelope(value, ttl, self._now()))
        return True

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        env = await self.get_envelope(key)
        if not values_equal(None if env is None else env.value, expected):
            return False
        self._data[key] = encode_envelope(make_envelope(new_value, ttl, self._now()))
        return True

    async def touch(self, key: str, ttl: float | None) -> bool:
        env = await self.get_envelope(key)
        if env is None:
            return False
        self._data[key] = encode_envelope(make_envelope(env.value, ttl, self._now()))
        return True

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        env = await self.get_envelope(key)
        val = next_numeric(None if env is None else env.value, amount)
        new_env = Envelope(
            val,
            None if env is None else env.expires_at,
            None if env is None else env.stale_at,
        )
        self._data[key] = encode_envelope(new_env)
        return val

    async def forget(self, key: str) -> bool:
        return self._data.pop(key, None) is not None

    async def flush(self) -> int:
        count = len(self._data)
        self._data.clear()
        return count

    async def prune(self) -> int:
        now = self._now()
        keys = [k for k, raw in self._data.items() if decode_envelope(raw).is_expired(now)]
        for k in keys:
            self._data.pop(k, None)
        locks = [n for n, (_, exp) in self._locks.items() if exp <= now]
        for n in locks:
            self._locks.pop(n, None)
        return len(keys) + len(locks)

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        now = self._now()
        existing = self._locks.get(name)
        if existing is not None and existing[1] > now:
            return False
        self._locks[name] = (owner, now + max(0.0, float(ttl_seconds)))
        return True

    async def release_lock(self, name: str, owner: str) -> bool:
        existing = self._locks.get(name)
        if existing is None or existing[0] != owner:
            return False
        self._locks.pop(name, None)
        return True

    async def force_release_lock(self, name: str) -> None:
        self._locks.pop(name, None)


def has_local_locks(cache: Any) -> bool:
    """Whether another process can hold the same lock of ``cache`` (a ``CacheManager``)."""
    return isinstance(cache.use().store, (MemoryStore, DiscardStore))
