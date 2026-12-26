"""Clock-aware fixed-window RateLimiter, Limit, Quota, and TooManyAttemptsError."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self

from karu._internal.errors import KaruError, ServiceUnavailableError, TooManyAttemptsError
from karu._internal.outage import service_errors
from karu._internal.protocols import Clock
from karu.cache.store import advance_window, live_window, now_ts, window_value

__all__ = [
    "Limit",
    "Quota",
    "RateLimitContentionError",
    "RateLimiter",
    "RateLimiterFn",
    "TooManyAttemptsError",
]

type RateLimiterFn = Callable[[Any], Limit | Awaitable[Limit | None] | None]

_logger = logging.getLogger("karu.rate")
_CAS_RETRIES = 16
_BACKOFF_BASE = 0.001
_BACKOFF_CAP = 0.05


class RateLimitContentionError(KaruError):
    """Raised when a non-atomic store cannot record a hit after repeated CAS conflicts."""


async def _backoff(attempt: int) -> None:
    """Sleep a full-jitter exponential delay so contending writers de-synchronise."""
    ceiling = min(_BACKOFF_CAP, _BACKOFF_BASE * (2**attempt))
    await asyncio.sleep(random.uniform(0.0, ceiling))  # noqa: S311 - jitter, not security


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
    """Fixed-window rate limiter backed by any Karu cache store or Repository.

    Stores exposing ``increment_window`` (all built-in stores) count atomically in one operation.
    Other stores fall back to compare-and-swap with jittered back-off. The window is persisted as
    ``{"count": int, "reset_at": float}`` in both modes, so ``check``/``remaining`` work on either.
    """

    def __init__(self, cache_store: Any, *, clock: Clock | None = None) -> None:
        self._store = cache_store
        self._clock = clock
        self._named: dict[str, RateLimiterFn] = {}

    def define(self, name: str, fn: RateLimiterFn) -> Self:
        """Register a named per-App limiter: ``fn(request) -> Limit | None`` (sync or async).

        Resolve it in routes with ``Throttle("api")`` / ``Throttle.named("api")``.
        """
        if not name or not name.strip():
            raise ValueError("Rate limiter name must be a non-empty string.")
        self._named[name.strip()] = fn
        return self

    def for_(self, name: str, fn: RateLimiterFn) -> Self:
        """Alias of :meth:`define`."""
        return self.define(name, fn)

    def limiter(self, name: str) -> RateLimiterFn | None:
        """Return the named rate limiter callback if registered, else None."""
        return self._named.get(name.strip())

    def has(self, name: str) -> bool:
        """Return True when a limiter named ``name`` is registered."""
        return name.strip() in self._named

    def names(self) -> tuple[str, ...]:
        """Return the registered limiter names."""
        return tuple(self._named)

    def _now(self) -> float:
        return now_ts(self._clock)

    async def _bump(self, key: str, decay: float, ceiling: int | None = None) -> tuple[int, float]:
        """Record one hit and return ``(count, reset_at)``.

        With ``ceiling`` set, the CAS fallback refuses to bump a window already at the ceiling
        (returning its current state) so denied attempts do not burn the counter.
        """
        atomic = getattr(self._store, "increment_window", None)
        if callable(atomic):
            result: tuple[int, float] = await atomic(key, ttl=decay)
            return result
        cas = getattr(self._store, "compare_and_swap", None)
        if not callable(cas):  # no atomic primitive at all: best-effort read-modify-write
            now = self._now()
            count, reset_at = advance_window(await self._store.get(key), now, decay)
            await self._store.put(
                key, window_value(count, reset_at), ttl=clamp_decay(reset_at - now)
            )
            return count, reset_at
        for attempt in range(_CAS_RETRIES):
            now = self._now()
            raw = await self._store.get(key)
            window = live_window(raw, now)
            if window is not None and ceiling is not None and window[0] >= ceiling:
                return window[0] + 1, window[1]
            count, reset_at = advance_window(raw, now, decay)
            new_state = window_value(count, reset_at)
            expected = raw if window is not None else None
            if await cas(key, expected, new_state, ttl=clamp_decay(reset_at - now)):
                return count, reset_at
            await _backoff(attempt)
        raise RateLimitContentionError(
            f"Could not record rate-limit hit for {key!r} after {_CAS_RETRIES} CAS attempts."
        )

    async def hit(self, key: str, decay_seconds: float) -> int:
        """Increment the counter for key and return the new attempt count."""
        count, _ = await self._bump(key, clamp_decay(decay_seconds))
        return count

    async def check(self, key: str, max_attempts: int, decay_seconds: float) -> Quota:
        """Inspect current quota without consuming an attempt."""
        decay = clamp_decay(decay_seconds)
        if max_attempts <= 0:
            return Quota(allowed=False, remaining=0, retry_after=decay, limit=0)
        now = self._now()
        window = live_window(await self._store.get(key), now)
        count = 0 if window is None else window[0]
        allowed = count < max_attempts
        remaining = max(0, max_attempts - count)
        retry_after = 0.0 if (allowed or window is None) else max(0.0, window[1] - now)
        return Quota(
            allowed=allowed, remaining=remaining, retry_after=retry_after, limit=max_attempts
        )

    async def attempt(self, key: str, max_attempts: int, decay_seconds: float) -> Quota:
        """Consume one attempt if below max_attempts, otherwise return denied Quota.

        Raises ``ServiceUnavailableError`` (503) if the cache store fails, as when it can't be
        reached: attempts that nobody counts are not let through.
        """
        decay = clamp_decay(decay_seconds)
        if max_attempts <= 0:
            return Quota(allowed=False, remaining=0, retry_after=decay, limit=0)
        try:
            count, reset_at = await self._bump(key, decay, ceiling=max_attempts)
        except RateLimitContentionError:
            # Fail closed: never admit a request whose hit could not be recorded.
            return Quota(allowed=False, remaining=0, retry_after=decay, limit=max_attempts)
        except service_errors() as exc:
            _logger.error("The rate limiter can't use its cache store: %s", exc, exc_info=exc)
            raise ServiceUnavailableError(headers={"Retry-After": "5"}) from exc
        if count > max_attempts:
            return Quota(
                allowed=False,
                remaining=0,
                retry_after=max(0.0, reset_at - self._now()),
                limit=max_attempts,
            )
        return Quota(
            allowed=True,
            remaining=max(0, max_attempts - count),
            retry_after=0.0,
            limit=max_attempts,
        )

    async def first_refusal(self, key: str, retry_after: float) -> bool:
        """Return True for one caller only until ``retry_after`` seconds have passed.

        For what must happen once when a key is refused, such as writing a log line, however many
        requests follow and whichever process gets them.
        """
        try:
            return bool(
                await self._store.add(f"karu:refused:{key}", 1, ttl=clamp_decay(retry_after))
            )
        except Exception as exc:  # a line that is missing must not change the answer
            _logger.debug("Could not mark the refusal of a rate limit key: %s", exc)
            return False

    async def clear(self, key: str) -> None:
        """Reset all attempts for key."""
        await self._store.forget(key)

    async def remaining(self, key: str, max_attempts: int) -> int:
        """Return remaining attempts in the current window."""
        window = live_window(await self._store.get(key), self._now())
        count = 0 if window is None else window[0]
        return max(0, max_attempts - count)

    async def available_in(self, key: str) -> float:
        """Return seconds until the current window resets (0.0 if none)."""
        now = self._now()
        window = live_window(await self._store.get(key), now)
        if window is None:
            return 0.0
        return max(0.0, window[1] - now)
