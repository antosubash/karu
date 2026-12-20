"""Clock-aware fixed-window RateLimiter, Limit, Quota, and TooManyAttemptsError."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self

from karu._internal.errors import TooManyAttemptsError
from karu._internal.protocols import Clock
from karu.cache.store import now_ts

__all__ = ["Limit", "Quota", "RateLimiter", "RateLimiterFn", "TooManyAttemptsError"]

type RateLimiterFn = Callable[[Any], Limit | Awaitable[Limit | None] | None]

_CAS_RETRIES = 16


def clamp_decay(decay_seconds: float) -> float:
    return max(0.001, float(decay_seconds))


@dataclass(frozen=True, slots=True)
class Limit:
    """Rate limit specification: max_attempts per decay_seconds window, or unlimited."""

    max_attempts: int
    decay_seconds: float
    key: str = ""
    unlimited: bool = False

    @classmethod
    def none(cls) -> Limit:
        """Return an unlimited marker bypassing rate limiting."""
        return cls(max_attempts=0, decay_seconds=0.0, key="", unlimited=True)

    @classmethod
    def per(cls, max_attempts: int, decay_seconds: float, *, key: str | None = "") -> Limit:
        return cls(max_attempts=max_attempts, decay_seconds=float(decay_seconds), key=key or "")

    @classmethod
    def per_second(cls, max_attempts: int, *, key: str | None = "") -> Limit:
        return cls(max_attempts=max_attempts, decay_seconds=1.0, key=key or "")

    @classmethod
    def per_minute(cls, max_attempts: int, *, key: str | None = "") -> Limit:
        return cls(max_attempts=max_attempts, decay_seconds=60.0, key=key or "")

    @classmethod
    def per_hour(cls, max_attempts: int, *, key: str | None = "") -> Limit:
        return cls(max_attempts=max_attempts, decay_seconds=3600.0, key=key or "")

    @classmethod
    def per_day(cls, max_attempts: int, *, key: str | None = "") -> Limit:
        return cls(max_attempts=max_attempts, decay_seconds=86400.0, key=key or "")


@dataclass(frozen=True, slots=True)
class Quota:
    """Outcome of checking or consuming a rate limit window."""

    allowed: bool
    remaining: int
    retry_after: float
    limit: int


class RateLimiter:
    """Fixed-window JSON rate limiter backed by any Karu cache store or Repository."""

    def __init__(self, cache_store: Any, *, clock: Clock | None = None) -> None:
        self._store = cache_store
        self._clock = clock
        self._named: dict[str, RateLimiterFn] = {}

    def for_(self, name: str, fn: RateLimiterFn) -> Self:
        """Register a named per-App rate limiter rule evaluated for each request."""
        if not name or not name.strip():
            raise ValueError("Rate limiter name must be a non-empty string.")
        self._named[name.strip()] = fn
        return self

    def limiter(self, name: str) -> RateLimiterFn | None:
        """Return the named rate limiter callback if registered, else None."""
        return self._named.get(name.strip())

    def _now(self) -> float:
        return now_ts(self._clock)

    @staticmethod
    def _parse_window(raw: Any, now: float) -> tuple[int, float] | None:
        if not isinstance(raw, dict):
            return None
        reset_at = raw.get("reset_at")
        count = raw.get("count")
        if reset_at is None or count is None:
            return None
        reset_ts = float(reset_at)
        if now >= reset_ts:
            return None
        return int(count), reset_ts

    async def hit(self, key: str, decay_seconds: float) -> int:
        """Increment the counter for key and return the new attempt count."""
        decay = clamp_decay(decay_seconds)
        cas = getattr(self._store, "compare_and_swap", None)
        for _ in range(_CAS_RETRIES):
            now = self._now()
            raw = await self._store.get(key)
            window = self._parse_window(raw, now)
            if window is None:
                count = 1
                reset_at = now + decay
                ttl = decay
            else:
                count = window[0] + 1
                reset_at = window[1]
                ttl = clamp_decay(reset_at - now)
            new_state = {"count": count, "reset_at": reset_at}
            if not callable(cas):
                await self._store.put(key, new_state, ttl=ttl)
                return count
            expected = raw if window is not None else None
            if await cas(key, expected, new_state, ttl=ttl):
                return count
        # Fallback best-effort increment if heavy CAS contention exhausts retries
        now = self._now()
        window = self._parse_window(await self._store.get(key), now)
        count = 1 if window is None else window[0] + 1
        reset_at = now + decay if window is None else window[1]
        await self._store.put(
            key, {"count": count, "reset_at": reset_at}, ttl=clamp_decay(reset_at - now)
        )
        return count

    async def check(self, key: str, max_attempts: int, decay_seconds: float) -> Quota:
        """Inspect current quota without consuming an attempt."""
        decay = clamp_decay(decay_seconds)
        if max_attempts <= 0:
            return Quota(allowed=False, remaining=0, retry_after=decay, limit=0)
        now = self._now()
        window = self._parse_window(await self._store.get(key), now)
        count = 0 if window is None else window[0]
        allowed = count < max_attempts
        remaining = max(0, max_attempts - count)
        retry_after = 0.0 if (allowed or window is None) else max(0.0, window[1] - now)
        return Quota(
            allowed=allowed, remaining=remaining, retry_after=retry_after, limit=max_attempts
        )

    async def attempt(self, key: str, max_attempts: int, decay_seconds: float) -> Quota:
        """Consume one attempt if below max_attempts, otherwise return denied Quota."""
        decay = clamp_decay(decay_seconds)
        if max_attempts <= 0:
            return Quota(allowed=False, remaining=0, retry_after=decay, limit=0)
        cas = getattr(self._store, "compare_and_swap", None)
        for _ in range(_CAS_RETRIES):
            now = self._now()
            raw = await self._store.get(key)
            window = self._parse_window(raw, now)
            if window is not None and window[0] >= max_attempts:
                return Quota(
                    allowed=False,
                    remaining=0,
                    retry_after=max(0.0, window[1] - now),
                    limit=max_attempts,
                )
            if window is None:
                count = 1
                reset_at = now + decay
                ttl = decay
            else:
                count = window[0] + 1
                reset_at = window[1]
                ttl = clamp_decay(reset_at - now)
            new_state = {"count": count, "reset_at": reset_at}
            if not callable(cas):
                await self._store.put(key, new_state, ttl=ttl)
                return Quota(
                    allowed=True,
                    remaining=max(0, max_attempts - count),
                    retry_after=0.0,
                    limit=max_attempts,
                )
            expected = raw if window is not None else None
            if await cas(key, expected, new_state, ttl=ttl):
                return Quota(
                    allowed=True,
                    remaining=max(0, max_attempts - count),
                    retry_after=0.0,
                    limit=max_attempts,
                )
        # Fail closed when CAS retries are exhausted under heavy contention.
        return Quota(allowed=False, remaining=0, retry_after=decay, limit=max_attempts)

    async def clear(self, key: str) -> None:
        """Reset all attempts for key."""
        await self._store.forget(key)

    async def remaining(self, key: str, max_attempts: int) -> int:
        """Return remaining attempts in the current window."""
        window = self._parse_window(await self._store.get(key), self._now())
        count = 0 if window is None else window[0]
        return max(0, max_attempts - count)

    async def available_in(self, key: str) -> float:
        """Return seconds until the current window resets (0.0 if none)."""
        now = self._now()
        window = self._parse_window(await self._store.get(key), now)
        if window is None:
            return 0.0
        return max(0.0, window[1] - now)
