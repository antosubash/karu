"""Routes and middleware stack for ``karu-monitor``."""

from __future__ import annotations

from collections.abc import Callable

from karu.auth import via
from karu.brand import ThemeStylesheet
from karu.middleware import CacheHeaders, PreventStaleDatabaseReads, SecurityHeaders
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.web import Request, Response

from karu_monitor.handlers import (
    activity,
    exceptions,
    overview,
    queries,
    requests,
    settings,
    stream,
)
from karu_monitor.middleware import (
    ApplyMonitorBrand,
    RequireMonitorManage,
    RequireMonitorView,
    signed_in_user,
)

__all__ = ["routes_at"]

_CONTENT_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def routes_at(
    path: str,
    session: StartSession,
    *,
    stylesheet: ThemeStylesheet | None = None,
) -> Callable[[Router], None]:
    """Return a registrar callback mounting the monitor UI under ``path``."""

    def register(router: Router) -> None:
        before = len(router.routes)
        if stylesheet is not None:

            async def _serve_monitor_theme(request: Request) -> Response:
                request.same_for_everyone()
                return stylesheet.serve_response(version=request.query_params.get("v", ""))

            router.get(stylesheet.path, _serve_monitor_theme).name("monitor.theme")

        panel = router.prefix(path).name("monitor.")
        base = panel.middleware(
            SecurityHeaders(frame_options="DENY", content_security_policy=_CONTENT_POLICY),
            CacheHeaders(cache_control="no-store"),
            ApplyMonitorBrand(),
            EncryptCookies(),
            session,
            via(signed_in_user).optional(),
            ValidateCSRFToken(),
            PreventStaleDatabaseReads(),
            RequireMonitorView(),
        )
        base.group(_monitor_routes)
        for route in router.routes[before:]:
            route.openapi(include_in_schema=False)

    return register


def _monitor_routes(router: Router) -> None:
    router.get("/", overview.index).name("overview")

    router.get("/requests", requests.index).name("requests.index")
    router.get("/requests/{id}", requests.show).name("requests.show")

    router.get("/queries", queries.index).name("queries.index")
    router.get("/queries/{id}", queries.show).name("queries.show")

    router.get("/exceptions", exceptions.index).name("exceptions.index")
    router.get("/exceptions/{id}", exceptions.show).name("exceptions.show")

    router.get("/activity", activity.index).name("activity.index")
    router.get("/activity/{id}", activity.show).name("activity.show")

    router.get("/stream", stream.stream).name("stream")

    router.get("/settings", settings.index).name("settings.index")
    router.middleware(RequireMonitorManage()).group(_manage_routes)


def _manage_routes(router: Router) -> None:
    router.post("/settings/recording", settings.toggle_recording).name("settings.toggle_recording")
    router.post("/settings/clear", settings.clear_entries).name("settings.clear")
    router.post("/settings/{key}", settings.update).name("settings.update")
    router.post("/settings/{key}/reset", settings.destroy).name("settings.destroy")
