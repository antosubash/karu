"""In-process cache store."""

from __future__ import annotations

from karu._internal.protocols import Clock
from karu.cache.store import (
    DROP,
    BaseEnvelopeStore,
    Envelope,
    EnvelopeChange,
    encode_envelope,
    live_envelope,
    with_ttl,
)

__all__ = ["MemoryStore"]

_MIN_WRITES_PER_SWEEP = 1000


class MemoryStore(BaseEnvelopeStore):
    """In-memory JSON-isolated cache store with clock-aware TTL and atomic locks.

    Expired entries are dropped as new ones are written, so the store holds at most about twice
    the live entries (plus a small constant).
    """

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._data: dict[str, tuple[bytes, float | None]] = {}
        self._locks: dict[str, tuple[str, float]] = {}
        self._writes_until_sweep = _MIN_WRITES_PER_SWEEP

    def _read(self, key: str) -> Envelope | None:
        raw, _ = self._data.get(key, (None, None))
        return live_envelope(raw, self._now())

    def _write(self, key: str, envelope: Envelope) -> None:
        self._data[key] = (encode_envelope(envelope), envelope.hard_expiry())
        self._sweep_when_due()

    def _sweep_when_due(self) -> None:
        self._writes_until_sweep -= 1
        if self._writes_until_sweep <= 0:
            self._sweep()

    def _sweep(self) -> int:
        now = self._now()
        keys = [k for k, (_, expiry) in self._data.items() if expiry is not None and expiry <= now]
        for key in keys:
            del self._data[key]
        locks = [name for name, (_, expiry) in self._locks.items() if expiry <= now]
        for name in locks:
            del self._locks[name]
        # Wait for as many writes as there are entries to look at, so a write stays cheap.
        self._writes_until_sweep = max(_MIN_WRITES_PER_SWEEP, len(self._data) + len(self._locks))
        return len(keys) + len(locks)

    async def get_envelope(self, key: str) -> Envelope | None:
        return self._read(key)

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        self._write(key, with_ttl(envelope, ttl, self._now()))
        return True

    async def update_envelope(self, key: str, change: EnvelopeChange) -> bool:
        # No await between the read and the write, so no other task can get in between.
        new = change(self._read(key))
        if new is None:
            return False
        if new is DROP:
            del self._data[key]
        else:
            self._write(key, new)
        return True

    async def forget(self, key: str) -> bool:
        return self._data.pop(key, None) is not None

    async def flush(self) -> int:
        count = len(self._data)
        self._data.clear()
        return count

    async def prune(self) -> int:
        return self._sweep()

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        now = self._now()
        existing = self._locks.get(name)
        if existing is not None and existing[1] > now:
            return False
        self._locks[name] = (owner, now + max(0.0, float(ttl_seconds)))
        self._sweep_when_due()
        return True

    async def release_lock(self, name: str, owner: str) -> bool:
        existing = self._locks.get(name)
        if existing is None or existing[0] != owner:
            return False
        self._locks.pop(name, None)
        return True

    async def force_release_lock(self, name: str) -> None:
        self._locks.pop(name, None)
