"""Built-in queue job middleware: WithoutOverlapping and RateLimited."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.checks import positive_seconds
from karu._internal.scope import current_unit, get_attr_without_masking
from karu.queue.contracts import (
    JobEnvelope,
    JobReleasedError,
    NextJobMiddleware,
    QueueError,
)

__all__ = ["RateLimited", "WithoutOverlapping"]


def _resolve_cache(explicit_cache: Any) -> Any:
    if explicit_cache is not None:
        return explicit_cache
    unit = current_unit()
    if unit is not None:
        cache = get_attr_without_masking(unit.app, "cache")
        if cache is not None:
            return cache
    raise QueueError("Middleware requires a cache store (pass cache= or attach app.cache).")


class WithoutOverlapping:
    """Prevent concurrent execution of jobs sharing the same key using a cache lock."""

    def __init__(
        self,
        key_fn: Callable[[Any, JobEnvelope], str],
        *,
        expires_after: float = 300.0,
        release_delay: float = 1.0,
        dont_release: bool = False,
        cache: Any = None,
    ) -> None:
        self._key_fn = key_fn
        self._expires_after = positive_seconds("expires_after", expires_after)
        self._release_delay = max(0.0, float(release_delay))
        self._dont_release = bool(dont_release)
        self._cache = cache

    async def handle(self, job: Any, envelope: JobEnvelope, next: NextJobMiddleware) -> Any:
        cache = _resolve_cache(self._cache)
        lock_key = f"karu:q:overlap:{self._key_fn(job, envelope)}"
        lock = cache.lock(lock_key, seconds=self._expires_after)
        acquired = await lock.acquire()
        if not acquired:
            if self._dont_release:
                return None
            raise JobReleasedError(
                delay=self._release_delay, reason=f"Overlapping lock: {lock_key}"
            )
        try:
            return await next()
        finally:
            await lock.release()


class RateLimited:
    """Limit job executions per key inside a fixed decay window backed by cache."""

    def __init__(
        self,
        key_fn: Callable[[Any, JobEnvelope], str],
        *,
        max_attempts: int = 10,
        decay_seconds: float = 60.0,
        release_delay: float | None = None,
        cache: Any = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1.")
        self._key_fn = key_fn
        self._max_attempts = int(max_attempts)
        self._decay_seconds = positive_seconds("decay_seconds", decay_seconds)
        self._release_delay = (
            self._decay_seconds if release_delay is None else max(0.0, float(release_delay))
        )
        self._cache = cache

    async def handle(self, job: Any, envelope: JobEnvelope, next: NextJobMiddleware) -> Any:
        cache = _resolve_cache(self._cache)
        key = f"karu:q:rate:{self._key_fn(job, envelope)}"
        window = getattr(cache, "increment_window", None)
        try:
            if window is None:
                raise NotImplementedError
            count, _ = await window(key, ttl=self._decay_seconds)
        except NotImplementedError:  # store without an atomic window counter
            await cache.add(key, 0, ttl=self._decay_seconds)
            count = int(await cache.increment(key, 1))
        if count > self._max_attempts:
            raise JobReleasedError(delay=self._release_delay, reason=f"Rate limit exceeded: {key}")
        return await next()
