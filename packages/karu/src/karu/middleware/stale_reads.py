"""Cross-request sticky-read middleware to prevent stale replica reads after writes."""

from __future__ import annotations

import math

from karu import cookie, dates
from karu._internal.scope import DB_STICKY_ALL_KEY, DB_STICKY_PREFIX, UnitScope, current_unit
from karu.cookie import SameSite
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["DEFAULT_STICKY_COOKIE", "DEFAULT_STICKY_WINDOW", "PreventStaleDatabaseReads"]

DEFAULT_STICKY_COOKIE = "karu_db_sticky"
DEFAULT_STICKY_WINDOW = 5.0
_STICKY_ALL_EXTRA_KEY = f"{DB_STICKY_PREFIX}{DB_STICKY_ALL_KEY}"
_DEFAULT_WRITE_METHODS: tuple[str, ...] = ("POST", "PUT", "PATCH", "DELETE")


def _parse_timestamp(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _unit_recorded_db_write(unit: UnitScope | None) -> bool:
    if unit is None or not unit.extras:
        return False
    return any(
        k.startswith(DB_STICKY_PREFIX) and k != _STICKY_ALL_EXTRA_KEY and bool(v)
        for k, v in unit.extras.items()
    )


class PreventStaleDatabaseReads:
    """Pin subsequent client reads to the primary DB for a short window after a write.

    After any mutating request (or any request that executes a sticky DB write), sets a
    short-lived timestamp cookie using ``karu.dates.now()``. Follow-up requests arriving
    within ``window`` seconds mark the active ``UnitScope`` so all DB reads route to the
    primary (writer) connection instead of a lagging read replica.
    """

    def __init__(
        self,
        *,
        window: float = DEFAULT_STICKY_WINDOW,
        cookie_name: str = DEFAULT_STICKY_COOKIE,
        write_methods: tuple[str, ...] = _DEFAULT_WRITE_METHODS,
        secure: bool | None = None,
        same_site: SameSite = "lax",
        path: str = "/",
        domain: str | None = None,
    ) -> None:
        if not math.isfinite(window) or window <= 0:
            raise ValueError("PreventStaleDatabaseReads window must be a positive finite number.")
        self._window = float(window)
        self._cookie_name = cookie_name
        self._write_methods = frozenset(m.upper() for m in write_methods)
        self._secure = secure
        self._same_site: SameSite = same_site
        self._path = path
        self._domain = domain

    async def handle(self, request: Request, next: Next) -> Response:
        unit = current_unit()
        now_ts = dates.now().timestamp()
        recorded_ts = _parse_timestamp(request.cookies.get(self._cookie_name))
        if (
            unit is not None
            and recorded_ts is not None
            and 0.0 <= (now_ts - recorded_ts) <= self._window
        ):
            unit.set_extra(_STICKY_ALL_EXTRA_KEY, True)

        resp = await next(request)

        did_write = _unit_recorded_db_write(unit) or (
            request.method.upper() in self._write_methods and resp.status < 500
        )
        if did_write:
            write_ts = math.floor(dates.now().timestamp() * 1000) / 1000
            secure = request.is_secure if self._secure is None else self._secure
            resp = resp.with_cookie(
                cookie.new(
                    self._cookie_name,
                    f"{write_ts:.3f}",
                    max_age=max(1, math.ceil(self._window)),
                    path=self._path,
                    domain=self._domain,
                    secure=secure,
                    httponly=True,
                    samesite=self._same_site,
                )
            )
        return resp
