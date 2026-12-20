"""API middleware: key auth, admin auth, per-key throttle and structured request logging."""

from __future__ import annotations

import hmac
import math
import time

from karu import date, log
from karu.auth import user as auth_user
from karu.auth import via
from karu.middleware import Next
from karu.rate import Limit, Throttle
from karu.web import ForbiddenError, Request, Response, TooManyAttemptsError, UnauthorizedError
from pulse.keys import find_key, hash_key
from pulse.models import ApiKey
from pulse.settings import PulseSettings

__all__ = ["AdminAuth", "KeyThrottle", "NoStore", "RequestLogging", "api_key_auth"]

INGEST_LIMITER = "ingest"


async def _resolve_key(r: Request) -> ApiKey | None:
    token = r.bearer_token() or r.headers.get("x-api-key")
    if not token:
        return None
    return await find_key(hash_key(token.strip()))


api_key_auth = via(_resolve_key)


class AdminAuth:
    """Static admin bearer token (constant-time compare); fails closed when unconfigured."""

    async def handle(self, r: Request, next: Next) -> Response:
        expected = r.app.services_of(PulseSettings).admin_token
        supplied = r.bearer_token() or ""
        if not expected:
            raise ForbiddenError("Admin API is disabled.")
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise UnauthorizedError("Invalid admin token.")
        return await next(r)


class KeyThrottle:
    """Per-API-key fixed-window limit stored in the shared cache (Redis => cross-process).

    The named limiter is registered lazily on the first request because ``Options`` has no
    post-boot hook that receives the ``App`` (see FINDINGS.md).
    """

    def __init__(self) -> None:
        self._throttle = Throttle.named(INGEST_LIMITER)

    async def _atomic(self, r: Request, next: Next) -> Response:
        """Laravel-style window: one atomic ``INCR`` per request (no CAS retry loop)."""
        key = auth_user(ApiKey)
        if key is None:
            return await next(r)
        window = r.app.services_of(PulseSettings).rate_window_seconds
        now = date.now().timestamp()
        slot = int(now // window)
        cache_key = f"rl:{key.id}:{slot}"
        hits = int(await r.app.cache.increment(cache_key))
        if hits == 1:
            await r.app.cache.touch(cache_key, window + 5)
        remaining = max(0, key.rate_limit - hits)
        if hits > key.rate_limit:
            retry = max(1, math.ceil((slot + 1) * window - now))
            raise TooManyAttemptsError(retry_after=retry, limit=key.rate_limit, remaining=0)
        resp = await next(r)
        return resp.with_header("X-RateLimit-Limit", str(key.rate_limit)).with_header(
            "X-RateLimit-Remaining", str(remaining)
        )

    async def handle(self, r: Request, next: Next) -> Response:
        if r.app.services_of(PulseSettings).throttle_impl == "atomic":
            return await self._atomic(r, next)
        limiter = r.app.rate_limiter
        if limiter.limiter(INGEST_LIMITER) is None:
            window = r.app.services_of(PulseSettings).rate_window_seconds

            def _limit(req: Request) -> Limit:
                key = auth_user(ApiKey)
                if key is None:
                    return Limit.none()
                return Limit.per(key.rate_limit, window, key=f"key:{key.id}")

            limiter.for_(INGEST_LIMITER, _limit)
        return await self._throttle.handle(r, next)


class RequestLogging:
    """Binds request/key attributes to the unit's log scope and emits one access line."""

    async def handle(self, r: Request, next: Next) -> Response:
        started = time.perf_counter()
        log.with_(request_id=r.request_id)
        resp = await next(r)
        key = auth_user(ApiKey)  # resolved by the inner auth middleware
        log.info(
            "api.request",
            method=r.method,
            path=r.path,
            status=resp.status,
            route=r.route_name or r.route_pattern,
            api_key_id=key.id if key is not None else None,
            ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return resp


class NoStore:
    """API responses are never cacheable by intermediaries unless a handler says otherwise."""

    async def handle(self, r: Request, next: Next) -> Response:
        resp = await next(r)
        if "cache-control" not in resp.headers:
            resp = resp.with_header("Cache-Control", "no-store")
        return resp
