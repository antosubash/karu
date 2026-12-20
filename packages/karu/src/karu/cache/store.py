"""Cache envelope encoding, protocols, and shared helpers."""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from karu._internal.clock import clock_timestamp
from karu._internal.errors import KaruError
from karu._internal.json import decode_json, encode_json, encode_json_str
from karu._internal.protocols import Clock

__all__ = [
    "BaseEnvelopeStore",
    "Envelope",
    "EnvelopeStore",
    "LockStore",
    "LockTimeoutError",
    "ManyStore",
    "PruningStore",
    "Store",
    "WindowStore",
    "advance_window",
    "decode_envelope",
    "encode_envelope",
    "encode_envelope_str",
    "make_envelope",
    "next_numeric",
    "now_ts",
    "resolve_ttl_expiry",
    "values_equal",
    "window_value",
]


class LockTimeoutError(KaruError):
    """Raised when an atomic cache lock cannot be acquired before timeout."""


@dataclass(slots=True)
class Envelope:
    """JSON-safe cache entry with optional fresh and stale expiry timestamps."""

    value: Any
    expires_at: float | None = None
    stale_at: float | None = None

    def is_expired(self, now: float) -> bool:
        """Return True once the entry is past its hard expiry (stale_at or expires_at)."""
        limit = self.stale_at if self.stale_at is not None else self.expires_at
        return limit is not None and now >= limit

    def is_fresh(self, now: float) -> bool:
        """Return True while the entry is still within its fresh window."""
        return self.expires_at is None or now < self.expires_at

    def is_stale(self, now: float) -> bool:
        """Return True when past fresh expires_at but still before stale_at."""
        return (
            self.expires_at is not None
            and self.stale_at is not None
            and self.expires_at <= now < self.stale_at
        )

    def hard_expiry(self) -> float | None:
        """Return the timestamp at which the underlying store may evict this entry."""
        return self.stale_at if self.stale_at is not None else self.expires_at


now_ts = clock_timestamp


def resolve_ttl_expiry(ttl: float | None, now: float) -> float | None:
    """Convert an optional relative TTL (seconds) to an absolute epoch expiry."""
    if ttl is None:
        return None
    return now + max(0.0, float(ttl))


def make_envelope(value: Any, ttl: float | None, now: float) -> Envelope:
    """Construct a standard cache Envelope with optional relative TTL."""
    return Envelope(value=value, expires_at=resolve_ttl_expiry(ttl, now), stale_at=None)


def encode_envelope(env: Envelope) -> bytes:
    """Encode an Envelope to UTF-8 JSON bytes."""
    return encode_json({"v": env.value, "e": env.expires_at, "s": env.stale_at})


def encode_envelope_str(env: Envelope) -> str:
    """Encode an Envelope to a JSON string."""
    return encode_json_str({"v": env.value, "e": env.expires_at, "s": env.stale_at})


def decode_envelope(raw: bytes | str) -> Envelope:
    """Decode UTF-8 JSON bytes or string back into an Envelope."""
    payload = decode_json(raw)
    if not isinstance(payload, dict) or "v" not in payload:
        raise ValueError("Invalid cache envelope payload.")
    raw_e = payload.get("e")
    raw_s = payload.get("s")
    expires_at = float(raw_e) if raw_e is not None else None
    stale_at = float(raw_s) if raw_s is not None else None
    return Envelope(value=payload["v"], expires_at=expires_at, stale_at=stale_at)


def values_equal(left: Any, right: Any) -> bool:
    """Compare JSON-decoded values without treating booleans as integers."""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return bool(left == right)


def next_numeric(current: Any, delta: int | float) -> int | float:
    """Apply an integer or float delta to an existing cached value."""
    if current is None:
        return delta
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        raise TypeError(f"Cannot increment/decrement non-numeric value of type {type(current)}.")
    if isinstance(current, int) and isinstance(delta, int):
        return current + delta
    return float(current) + float(delta)


def advance_window(current: Any, now: float, ttl: float) -> tuple[int, float]:
    """Return the next ``(count, reset_at)`` for a ``{"count", "reset_at"}`` window value.

    An absent, malformed, or expired window starts a fresh one lasting ``ttl`` seconds.
    """
    if isinstance(current, dict):
        count, reset_at = current.get("count"), current.get("reset_at")
        if count is not None and reset_at is not None and now < float(reset_at):
            return int(count) + 1, float(reset_at)
    return 1, now + max(0.001, float(ttl))


def window_value(count: int, reset_at: float) -> dict[str, Any]:
    """Build the JSON value used to persist a rate-limit window."""
    return {"count": count, "reset_at": reset_at}


@runtime_checkable
class WindowStore(Protocol):
    """Optional atomic fixed-window counter extension used by ``RateLimiter``."""

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically bump the window counter at ``key``; return ``(count, reset_at)``.

        The window starts on the first hit and expires ``ttl`` seconds later. The stored value
        is ``{"count": int, "reset_at": float}`` so ``get(key)`` stays readable.
        """
        ...


@runtime_checkable
class Store(Protocol):
    """Core async cache store protocol."""

    async def get(self, key: str, default: Any = None) -> Any: ...

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool: ...

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool: ...

    async def compare_and_swap(
        self,
        key: str,
        expected: Any,
        new_value: Any,
        ttl: float | None = None,
    ) -> bool: ...

    async def touch(self, key: str, ttl: float | None) -> bool: ...

    async def increment(self, key: str, amount: int | float = 1) -> int | float: ...

    async def decrement(self, key: str, amount: int | float = 1) -> int | float: ...

    async def forget(self, key: str) -> bool: ...

    async def flush(self) -> int: ...


@runtime_checkable
class EnvelopeStore(Protocol):
    """Optional extension allowing stores to persist fresh/stale Envelope metadata."""

    async def get_envelope(self, key: str) -> Envelope | None: ...

    async def put_envelope(
        self, key: str, envelope: Envelope, ttl: float | None = None
    ) -> bool: ...


@runtime_checkable
class ManyStore(Protocol):
    """Optional batch read/write extension for cache stores."""

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]: ...

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool: ...


@runtime_checkable
class PruningStore(Protocol):
    """Optional extension for stores that prune expired entries explicitly."""

    async def prune(self) -> int: ...


@runtime_checkable
class LockStore(Protocol):
    """Distributed/atomic lock extension implemented by lock-capable cache stores."""

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool: ...

    async def release_lock(self, name: str, owner: str) -> bool: ...

    async def force_release_lock(self, name: str) -> None: ...


class BaseEnvelopeStore:
    """Shared convenience methods for envelope-backed cache stores."""

    _clock: Clock | None = None

    def _now(self) -> float:
        return now_ts(self._clock)

    async def get_envelope(self, key: str) -> Envelope | None:
        raise NotImplementedError

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        raise NotImplementedError

    async def get(self, key: str, default: Any = None) -> Any:
        env = await self.get_envelope(key)
        return default if env is None else env.value

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        return {key: await self.get(key) for key in keys}

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self.put_envelope(key, make_envelope(value, ttl, self._now()), ttl)

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        now = self._now()
        for key, value in values.items():
            await self.put_envelope(key, make_envelope(value, ttl, now), ttl)
        return True

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        return await self.increment(key, -amount)

    def _window_lock(self) -> asyncio.Lock:
        lock: asyncio.Lock | None = self.__dict__.get("_window_lock_obj")
        if lock is None:
            lock = self.__dict__["_window_lock_obj"] = asyncio.Lock()
        return lock

    def _window_guard(self) -> AbstractContextManager[None]:
        """Extra synchronous guard (e.g. cross-process flock) held during increment_window."""
        return contextlib.nullcontext()

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically (per store instance) bump a fixed-window counter."""
        async with self._window_lock():
            with self._window_guard():
                return await self._bump_window(key, ttl)

    async def _bump_window(self, key: str, ttl: float) -> tuple[int, float]:
        now = self._now()
        env = await self.get_envelope(key)
        count, reset_at = advance_window(None if env is None else env.value, now, ttl)
        await self.put_envelope(
            key, Envelope(window_value(count, reset_at), expires_at=reset_at), None
        )
        return count, reset_at

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        raise NotImplementedError
