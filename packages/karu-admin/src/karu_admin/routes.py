"""The pages of the panel, with the middleware that they need."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from operator import attrgetter

from karu.auth import Authenticate, via
from karu.brand import ThemeStylesheet
from karu.i18n import SetLocale
from karu.middleware import CacheHeaders, PreventStaleDatabaseReads, SecurityHeaders
from karu.rate import Throttle
from karu.routing import CompiledRouter, Handler, Router, compile_router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.web import MethodNotAllowedError, NotFoundError, Request, Response, render_error

from karu_admin.extensions import AdminPages, page_routes
from karu_admin.handlers import (
    audit as audit_handler,
)
from karu_admin.handlers import (
    caches,
    changes,
    dashboard,
    deletions,
    features,
    history,
    jobs,
    records,
    schedule,
    sessions,
    setups,
    workflows,
)
from karu_admin.handlers import settings as settings_handler
from karu_admin.middleware import (
    ApplyAdminBrand,
    CheckSetupReadiness,
    RequireAccess,
    RequireOperator,
    RequireViewer,
    signed_in_user,
)
from karu_admin.urls import login_address

# The panel loads nothing from elsewhere and writes no scripts or styles into its pages. Its only
# script is pwa_head()'s, from the app itself, which "self" allows as it does the manifest.
_CONTENT_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def routes_at(
    path: str,
    session: StartSession,
    *,
    stylesheet: ThemeStylesheet | None = None,
    pages: Sequence[AdminPages] = (),
) -> Callable[[Router], None]:
    """Return a function that registers the panel under ``path``.

    The routes have no stack of the app, so the panel works the same in every app.
    """

    def register(router: Router) -> None:
        before = len(router.routes)
        if stylesheet is not None:

            async def _serve_admin_theme(request: Request) -> Response:
                request.same_for_everyone()
                return stylesheet.serve_response(version=request.query_params.get("v", ""))

            router.get(stylesheet.path, _serve_admin_theme)

        panel_start = len(router.routes)
        panel = router.prefix(path).name("admin.").error_views("admin")
        base = panel.middleware(
            SecurityHeaders(frame_options="DENY", content_security_policy=_CONTENT_POLICY),
            CacheHeaders(cache_control="no-store"),
            ApplyAdminBrand(),
            SetLocale(),
            CheckSetupReadiness(path),
            EncryptCookies(),
            session,
            via(signed_in_user).optional(),
            SetLocale(),  # after the user, who can have a preferred language
            ValidateCSRFToken(),
            PreventStaleDatabaseReads(),  # a record that was just saved may not be in a replica yet
        )
        base.group(partial(_pages, path=path, added=pages))
        if path.strip().strip("/"):
            matcher = compile_router(router.routes[panel_start:], health_path=None)
            base.middleware(Authenticate(redirect_to=login_address), RequireAccess()).get(
                "/{path:path}", _unmatched(matcher)
            ).where("path", _not_logout).name("not_found")
        for route in router.routes[before:]:
            route.openapi(include_in_schema=False)

    return register


def _pages(router: Router, *, path: str, added: Sequence[AdminPages]) -> None:
    router.get("/login", sessions.create).name("login")
    # attempt_throttled() counts one address of an account, this one network's tries of all, also
    # those of someone who is signed in.
    router.post("/login", sessions.store).middleware(
        Throttle(20, 60, prefix="admin_login", key_fn=attrgetter("ip_network"))
    ).name("login.store")
    router.post("/logout", sessions.destroy).name("logout")
    router.get("/setup", setups.create).name("setup")
    router.post("/setup", setups.store).middleware(
        Throttle(20, 60, prefix="admin_setup", key_fn=attrgetter("ip_network"))
    ).name("setup.store")
    router.middleware(Authenticate(redirect_to=login_address), RequireAccess()).group(
        partial(_private_pages, path=path, added=added)
    )


def _private_pages(router: Router, *, path: str, added: Sequence[AdminPages]) -> None:
    """Every page but the sign-in goes here, so that none can be left open by mistake."""
    router.get("/", dashboard.index).name("dashboard")
    router.get("/data/{section}", records.index).name("records.index")
    router.get("/data/{section}/show/{record}", records.show).name("records.show")
    router.get("/data/{section}/new", changes.create).name("changes.create")
    router.post("/data/{section}/new", changes.store).name("changes.store")
    router.get("/data/{section}/edit/{record}", changes.edit).name("changes.edit")
    router.post("/data/{section}/edit/{record}", changes.update).name("changes.update")
    router.get("/data/{section}/delete/{record}", deletions.create).name("deletions.create")
    router.post("/data/{section}/delete/{record}", deletions.store).name("deletions.store")
    router.post("/data/{section}/restore/{record}", deletions.destroy).name("deletions.destroy")
    router.middleware(RequireOperator()).group(_operator_pages)
    for one in added:
        address = "/".join(("", *filter(None, (path.strip().strip("/"), one.name))))
        page_routes(router, one, RequireViewer(one.name), address)


def _not_logout(value: str) -> bool:
    """Let GET/HEAD /logout fall through to Karu's 405 Method Not Allowed without redirecting."""
    return value != "logout"


def _unmatched(matcher: CompiledRouter) -> Handler:
    """Keep unmatched GET/HEAD paths under the panel inside its middleware and error views."""

    async def handle(request: Request) -> Response:
        match = matcher.match(request.method, request.path, request.hostname)
        if match.kind == "method_not_allowed":
            return render_error(request, MethodNotAllowedError(match.allow))
        return render_error(request, NotFoundError())

    return handle


def _operator_pages(router: Router) -> None:
    """What concerns the running app and not its records."""
    router.get("/jobs", jobs.index).name("jobs.index")
    router.post("/jobs/retry", jobs.store_all).name("jobs.store_all")
    router.post("/jobs/delete", jobs.destroy_all).name("jobs.destroy_all")
    router.get("/jobs/{connection}/{job}", jobs.show).name("jobs.show")
    router.post("/jobs/{connection}/{job}/retry", jobs.store).name("jobs.store")
    router.post("/jobs/{connection}/{job}/delete", jobs.destroy).name("jobs.destroy")
    router.get("/schedule", schedule.index).name("schedule.index")
    router.post("/schedule/{task}/run", schedule.store).name("schedule.store")
    router.get("/audit", audit_handler.index).name("audit.index")
    router.get("/history", history.index).name("history.index")
    router.get("/cache", caches.index).name("caches.index")
    router.post("/cache/{store}/clear", caches.destroy).name("caches.destroy")
    router.get("/features", features.index).name("features.index")
    router.post("/features/{flag}/on", features.store).name("features.store")
    router.post("/features/{flag}/off", features.update).name("features.update")
    router.post("/features/{flag}/clear", features.destroy).name("features.destroy")
    router.get("/settings", settings_handler.index).name("settings.index")
    router.post("/settings/{setting}", settings_handler.update).name("settings.update")
    router.post("/settings/{setting}/reset", settings_handler.destroy).name("settings.destroy")
    router.get("/workflows", workflows.index).name("workflows.index")
    router.get("/workflows/{run}", workflows.show).name("workflows.show")
    router.post("/workflows/{run}/retry", workflows.store).name("workflows.store")
    router.post("/workflows/{run}/cancel", workflows.destroy).name("workflows.destroy")
