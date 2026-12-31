"""Access control, user resolution, and branding middleware for ``karu-monitor``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu import services_of
from karu.auth import Ability, Authenticatable, authorize, set_current_user
from karu.auth import user as current_user
from karu.view import share
from karu.web import ForbiddenError, Request, Response, UnauthorizedError

from karu_monitor.settings import MonitorConfig

__all__ = [
    "ApplyMonitorBrand",
    "RequireMonitorManage",
    "RequireMonitorView",
    "can_manage_now",
    "signed_in_user",
]


async def signed_in_user(request: Request) -> Authenticatable | None:
    """Resolve the signed-in user from the app's ``Options(users=...)`` when configured."""
    if request.app.users is None:
        return current_user()
    current = await request.app.session_guard.authenticate_request(request)
    if current is None:
        set_current_user(None)
    return current


async def _check_rule(rule: Ability[Any] | None, *, is_local: bool) -> None:
    if rule is None:
        if is_local:
            return
        raise ForbiddenError("Monitor access is disabled outside local development.")
    if current_user() is None:
        raise UnauthorizedError("Authentication is required to access the monitor.")
    await authorize(rule)


async def can_manage_now() -> bool:
    """Return True if the current request/user is allowed to change monitor settings or clear."""
    cfg = services_of(MonitorConfig)
    if cfg.can_manage is None:
        return cfg.is_local
    if current_user() is None:
        return False
    try:
        await authorize(cfg.can_manage)
    except Exception:
        return False
    return True


class RequireMonitorView:
    """Gate all ``/monitor`` read routes (fail-closed outside ``local``)."""

    async def handle(
        self,
        request: Request,
        next_handler: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        cfg = services_of(MonitorConfig)
        await _check_rule(cfg.can_view, is_local=cfg.is_local)
        return await next_handler(request)


class RequireMonitorManage:
    """Gate mutating ``/monitor`` routes (settings updates, pause/resume, clear)."""

    async def handle(
        self,
        request: Request,
        next_handler: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        cfg = services_of(MonitorConfig)
        await _check_rule(cfg.can_manage, is_local=cfg.is_local)
        return await next_handler(request)


class ApplyMonitorBrand:
    """Share the resolved ``Brand`` and theme stylesheet URL with monitor templates."""

    async def handle(
        self,
        request: Request,
        next_handler: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        cfg = services_of(MonitorConfig)
        brand = cfg.brand if cfg.brand is not None else request.app.brand
        theme_url = (
            cfg.stylesheet.url if cfg.stylesheet is not None else request.app.theme_stylesheet.url
        )
        share("monitor_brand", brand)
        share("monitor_theme_stylesheet", theme_url)
        return await next_handler(request)
