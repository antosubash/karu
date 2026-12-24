"""Cache envelope encoding, protocols, and shared helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable

from karu._internal.clock import clock_timestamp
from karu._internal.errors import KaruError
from karu._internal.json import decode_json, encode_json, json_value
from karu._internal.protocols import Clock

__all__ = [
    "DROP",
    "BaseEnvelopeStore",
    "Envelope",
    "EnvelopeChange",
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
    "live_envelope",
    "live_window",
    "make_envelope",
    "next_numeric",
    "now_ts",
    "pull_from",
    "resolve_ttl_expiry",
    "values_equal",
    "window_value",
    "with_ttl",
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


def with_ttl(envelope: Envelope, ttl: float | None, now: float) -> Envelope:
    """Apply ``ttl`` to an envelope that carries no expiry of its own."""
    if ttl is None or envelope.hard_expiry() is not None:
        return envelope
    return make_envelope(envelope.value, ttl, now)


def encode_envelope(env: Envelope) -> bytes:
    """Encode an Envelope to UTF-8 JSON bytes (an unset value is stored as ``null``)."""
    return b'{"v":%b,"e":%b,"s":%b}' % (
        encode_json(env.value),
        encode_json(env.expires_at),
        encode_json(env.stale_at),
    )


def encode_envelope_str(env: Envelope) -> str:
    """Encode an Envelope to a JSON string."""
    return encode_envelope(env).decode("utf-8")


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


def live_envelope(raw: bytes | str | None, now: float) -> Envelope | None:
    """Decode a stored entry; a missing, unreadable or expired one is a miss (``None``)."""
    if raw is None:
        return None
    try:
        env = decode_envelope(raw)
    except (TypeError, ValueError):
        return None
    return None if env.is_expired(now) else env


def values_equal(left: Any, right: Any) -> bool:
    """Compare JSON-decoded values without treating booleans as integers, at any depth."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(values_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(values_equal, left, right))
    return bool(left == right)


def next_numeric(current: Any, delta: int | float) -> int | float:
    """Apply an integer or float delta to an existing cached value (``None`` counts as absent)."""
    if current is None:
        return delta
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        raise TypeError(f"Cannot increment/decrement non-numeric value of type {type(current)}.")
    if isinstance(current, int) and isinstance(delta, int):
        return current + delta
    return float(current) + float(delta)


def live_window(current: Any, now: float) -> tuple[int, float] | None:
    """Read ``(count, reset_at)`` from a stored window, or ``None`` if malformed or over."""
    if not isinstance(current, dict):
        return None
    count, reset_at = current.get("count"), current.get("reset_at")
    if count is None or reset_at is None or now >= float(reset_at):
        return None
    return int(count), float(reset_at)


def advance_window(current: Any, now: float, ttl: float) -> tuple[int, float]:
    """Return the next ``(count, reset_at)`` for a ``{"count", "reset_at"}`` window value.

    An absent, malformed, or expired window starts a fresh one lasting ``ttl`` seconds.
    """
    window = live_window(current, now)
    if window is not None:
        return window[0] + 1, window[1]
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


DROP: Final = Envelope(None)
"""Returned by an ``EnvelopeChange`` to delete the entry. Compare it with ``is``."""

type EnvelopeChange = Callable[[Envelope | None], Envelope | None]


async def pull_from(store: Any, key: str, default: Any = None) -> Any:
    """Read and delete ``key``: in one step if ``store`` can, else as ``get`` then ``forget``."""
    atomic = getattr(store, "pull", None)
    if callable(atomic):
        return await atomic(key, default)
    missing = object()
    value = await store.get(key, missing)
    if value is missing or not await store.forget(key):
        return default
    return value


class BaseEnvelopeStore:
    """Shared behaviour for envelope-backed cache stores.

    A store implements ``get_envelope``, ``put_envelope`` and ``update_envelope``. Every other
    operation that depends on the current value is written once here on top of the last one.
    """

    _clock: Clock | None = None

    def _now(self) -> float:
        return now_ts(self._clock)

    async def get_envelope(self, key: str) -> Envelope | None:
        raise NotImplementedError

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        raise NotImplementedError

    async def update_envelope(self, key: str, change: EnvelopeChange) -> bool:
        """Atomically replace the live entry at ``key`` with ``change(entry)``.

        ``change`` gets ``None`` for a miss. It returns ``DROP`` to delete the entry, or ``None``
        to leave it alone, in which case the result is ``False``. It may
        run again when another writer gets in first.
        """
        raise NotImplementedError(f"{type(self).__name__} must implement update_envelope().")

    async def get(self, key: str, default: Any = None) -> Any:
        env = await self.get_envelope(key)
        return default if env is None else env.value

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        return {key: await self.get(key) for key in keys}

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self.put_envelope(key, make_envelope(value, ttl, self._now()))

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        now = self._now()
        for key, value in values.items():
            await self.put_envelope(key, make_envelope(value, ttl, now))
        return True

    async def pull(self, key: str, default: Any = None) -> Any:
        """Return the value and drop the entry in one step, so only one caller gets it."""
        result = default

        def take(env: Envelope | None) -> Envelope | None:
            nonlocal result
            result = default if env is None else env.value
            return None if env is None else DROP

        await self.update_envelope(key, take)
        return result

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        new = make_envelope(value, ttl, self._now())
        return await self.update_envelope(key, lambda env: new if env is None else None)

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        new = make_envelope(new_value, ttl, self._now())
        wanted = json_value(expected)

        def swap(env: Envelope | None) -> Envelope | None:
            return new if values_equal(None if env is None else env.value, wanted) else None

        return await self.update_envelope(key, swap)

    async def touch(self, key: str, ttl: float | None) -> bool:
        now = self._now()
        return await self.update_envelope(
            key, lambda env: None if env is None else make_envelope(env.value, ttl, now)
        )

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        result = amount

        def bump(env: Envelope | None) -> Envelope:
            nonlocal result
            env = env or Envelope(None)
            result = next_numeric(env.value, amount)
            return Envelope(result, env.expires_at, env.stale_at)

        await self.update_envelope(key, bump)
        return result

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        return await self.increment(key, -amount)

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically bump a fixed-window counter."""
        now = self._now()
        window = (0, now)

        def bump(env: Envelope | None) -> Envelope:
            nonlocal window
            window = advance_window(None if env is None else env.value, now, ttl)
            return Envelope(window_value(*window), expires_at=window[1])

        await self.update_envelope(key, bump)
        return window
