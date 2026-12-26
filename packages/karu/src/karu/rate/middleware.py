"""HTTP rate-limiting middleware backed by RateLimiter."""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable

from karu._internal.errors import HttpError, TooManyAttemptsError
from karu._internal.scope import get_attr_without_masking
from karu._internal.security_log import log_security
from karu.middleware.base import Next
from karu.rate.limiter import RateLimiter, clamp_decay
from karu.reverb.access import current_user_key
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["Throttle"]

type KeyFn = Callable[[Request], str]


def _visitor_key(request: Request) -> str:
    """Name the signed-in user, or else the visitor's network."""
    signed_in = current_user_key()
    return f"user:{signed_in}" if signed_in else request.ip_network


class Throttle:
    """Apply fixed-window rate limiting by signed-in user or IP network, or by your own key.

    It counts by user only when it runs after the middleware that signs the user in.
    """

    def __init__(
        self,
        max_attempts: int | str = 60,
        decay_seconds: float = 60.0,
        *,
        name: str | None = None,
        key_fn: KeyFn | None = None,
        limiter: RateLimiter | None = None,
        prefix: str = "throttle",
    ) -> None:
        if isinstance(max_attempts, str):  # Throttle("api") == Throttle(name="api")
            if name is not None:
                raise ValueError("Pass the limiter name either positionally or as name=, not both.")
            name, max_attempts = max_attempts, 60
        if name is not None and not name.strip():
            raise ValueError("Throttle name must be a non-empty string.")
        self._max_attempts = max(0, int(max_attempts))
        self._decay_seconds = clamp_decay(decay_seconds)
        self._name = name.strip() if name is not None else None
        self._key_fn = key_fn
        self._limiter = limiter
        self._prefix = prefix

    @classmethod
    def named(
        cls,
        name: str,
        *,
        key_fn: KeyFn | None = None,
        limiter: RateLimiter | None = None,
        prefix: str = "throttle",
    ) -> Throttle:
        """Build middleware resolving rate limits from ``app.rate_limiter.limiter(name)``."""
        return cls(name=name, key_fn=key_fn, limiter=limiter, prefix=prefix)

    def _resolve_limiter(self, request: Request) -> RateLimiter:
        if self._limiter is not None:
            return self._limiter
        app_limiter = (
            get_attr_without_masking(request.app, "rate_limiter")
            if request.app is not None
            else None
        )
        if app_limiter is None:
            raise RuntimeError("Throttle middleware requires a RateLimiter or app.rate_limiter.")
        return app_limiter

    def _identity(self, request: Request) -> str:
        return self._key_fn(request) if self._key_fn is not None else _visitor_key(request)

    def _resolve_key(self, request: Request) -> str:
        # The limit is part of the key: throttles with different limits must not share a window.
        limit = f"{self._max_attempts}/{self._decay_seconds:g}"
        return f"{self._prefix}:{limit}:{self._identity(request)}"

    async def handle(self, request: Request, next: Next) -> Response:
        limiter = self._resolve_limiter(request)
        if self._name is not None:
            rule_fn = limiter.limiter(self._name)
            if rule_fn is None:
                raise KeyError(f"Rate limiter {self._name!r} is not registered.")
            resolved = rule_fn(request)
            if inspect.isawaitable(resolved):
                resolved = await resolved
            if resolved is None or resolved.unlimited:
                return await next(request)
            max_attempts = max(0, int(resolved.max_attempts))
            decay_seconds = clamp_decay(resolved.decay_seconds)
            identity = resolved.key if resolved.key else self._identity(request)
            key = f"{self._prefix}:{self._name}:{identity}"
        else:
            max_attempts = self._max_attempts
            decay_seconds = self._decay_seconds
            key = self._resolve_key(request)
        quota = await limiter.attempt(key, max_attempts, decay_seconds)
        if not quota.allowed:
            retry_after = max(1, math.ceil(quota.retry_after))
            if await limiter.first_refusal(key, retry_after):
                signed_in = current_user_key()
                log_security(
                    request,
                    "http.request.throttled",
                    limit=quota.limit,
                    retry_after=retry_after,
                    **({"user": signed_in} if signed_in else {}),
                )
            raise TooManyAttemptsError(
                retry_after=retry_after, limit=quota.limit, remaining=quota.remaining
            )
        limit_headers = {
            "X-RateLimit-Limit": str(quota.limit),
            "X-RateLimit-Remaining": str(quota.remaining),
        }
        try:
            resp = await next(request)
        except HttpError as exc:  # the hit still counts, so 4xx/5xx responses carry it too
            for name, value in limit_headers.items():
                exc.headers.setdefault(name, value)
            raise
        if "x-ratelimit-limit" in resp.headers:  # a throttle after this one, closer to the client
            return resp
        for name, value in limit_headers.items():
            resp = resp.with_header(name, value)
        return resp
