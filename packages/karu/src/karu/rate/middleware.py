"""HTTP rate-limiting middleware backed by RateLimiter."""

from __future__ import annotations

import math
from collections.abc import Callable

from karu._internal.errors import TooManyAttemptsError
from karu._internal.scope import get_attr_without_masking
from karu.middleware.base import Next
from karu.rate.limiter import RateLimiter
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["Throttle"]

type KeyFn = Callable[[Request], str]


class Throttle:
    """Apply fixed-window rate limiting keyed by client IP network (IPv6 /64) or key_fn."""

    def __init__(
        self,
        max_attempts: int = 60,
        decay_seconds: float = 60.0,
        *,
        key_fn: KeyFn | None = None,
        limiter: RateLimiter | None = None,
        prefix: str = "throttle",
    ) -> None:
        self._max_attempts = max(1, int(max_attempts))
        self._decay_seconds = max(0.001, float(decay_seconds))
        self._key_fn = key_fn
        self._limiter = limiter
        self._prefix = prefix

    def _resolve_limiter(self, r: Request) -> RateLimiter:
        if self._limiter is not None:
            return self._limiter
        app_limiter = get_attr_without_masking(r.app, "rate_limiter") if r.app is not None else None
        if app_limiter is None:
            raise RuntimeError("Throttle middleware requires a RateLimiter or app.rate_limiter.")
        return app_limiter

    def _resolve_key(self, r: Request) -> str:
        identity = self._key_fn(r) if self._key_fn is not None else r.ip_network
        return f"{self._prefix}:{identity}"

    async def handle(self, r: Request, next: Next) -> Response:
        limiter = self._resolve_limiter(r)
        key = self._resolve_key(r)
        quota = await limiter.attempt(key, self._max_attempts, self._decay_seconds)
        if not quota.allowed:
            retry_after = max(1, math.ceil(quota.retry_after))
            raise TooManyAttemptsError(
                retry_after=retry_after, limit=quota.limit, remaining=quota.remaining
            )
        resp = await next(r)
        return resp.with_header("X-RateLimit-Limit", str(quota.limit)).with_header(
            "X-RateLimit-Remaining", str(quota.remaining)
        )
