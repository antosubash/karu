"""Inertia v3 server adapter for Karu (including realtime ``live()`` props over Reverb)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.errors import KaruError
from karu._internal.scope import current_unit, get_attr_without_masking, require_app
from karu.head.head import Head
from karu.inertia.devtools import DevToolsEntry, DevToolsRecorder
from karu.inertia.live import LIVE_EVENT_NAME, LiveProp, broadcast_live, live
from karu.inertia.middleware import InertiaMiddleware
from karu.inertia.page import INERTIA_FLASH_KEY, Page, resolve_page_dict
from karu.inertia.props import (
    JS_MAX_SAFE_INT,
    AlwaysProp,
    DeferProp,
    LazyProp,
    MergeProp,
    OnceProp,
    OptionalProp,
    ScrollProp,
    always,
    deep_merge,
    defer,
    lazy,
    merge,
    once,
    optional,
    preserve_big_integers,
    scroll,
)
from karu.inertia.render import (
    INERTIA_SHARED_EXTRA_KEY,
    InertiaManager,
    location_response,
    validate_inertia_location,
)
from karu.inertia.ssr import SSRClient, SSRResponse
from karu.session.session import HISTORY_OWNER_KEY
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "INERTIA_FLASH_KEY",
    "INERTIA_SHARED_EXTRA_KEY",
    "JS_MAX_SAFE_INT",
    "LIVE_EVENT_NAME",
    "AlwaysProp",
    "DeferProp",
    "DevToolsEntry",
    "DevToolsRecorder",
    "InertiaManager",
    "InertiaMiddleware",
    "LazyProp",
    "LiveProp",
    "MergeProp",
    "OnceProp",
    "OptionalProp",
    "Page",
    "SSRClient",
    "SSRResponse",
    "ScrollProp",
    "always",
    "broadcast_live",
    "clear_history",
    "deep_merge",
    "defer",
    "flash",
    "lazy",
    "live",
    "location",
    "merge",
    "once",
    "optional",
    "preserve_big_integers",
    "render",
    "render_page",
    "resolve_page_dict",
    "scroll",
    "share",
    "share_request",
    "validate_inertia_location",
]


def _manager_for(request: Request | None, caller: str) -> InertiaManager:
    """The manager of the request's own App, else of the active one."""
    app = request.app if request is not None and request.app is not None else require_app(caller)
    mgr = get_attr_without_masking(app, "inertia")
    if not isinstance(mgr, InertiaManager):
        raise KaruError("Application does not have a configured InertiaManager.")
    return mgr


def _resolve_request(caller: str, request: Request | None) -> Request:
    if request is not None:
        return request
    unit = current_unit()
    if unit is None or unit.request is None:
        raise KaruError(
            f"{caller}() requires an active Request: pass `request=request` explicitly, or call it "
            "from a request handler (it cannot work in scripts, ticks or `app.scope()` "
            "blocks that have no request)."
        )
    return unit.request


async def render(
    component: str,
    props: Mapping[str, Any] | None = None,
    *,
    request: Request | None = None,
    status: int = 200,
    head: Head | None = None,
    view_data: Mapping[str, Any] | None = None,
) -> Response:
    """Render an Inertia component using the active App's InertiaManager."""
    req = _resolve_request("inertia.render", request)
    return await _manager_for(req, "inertia.render").render(
        req, component, props, status=status, head=head, view_data=view_data
    )


async def render_page(page: Page, *, request: Request | None = None) -> Response:
    """Render an Inertia Page descriptor using the active App's InertiaManager."""
    req = _resolve_request("inertia.render_page", request)
    return await _manager_for(req, "inertia.render_page").render_page(req, page)


def share(key: str, value: Any) -> None:
    """Register an app-scoped shared prop on the active App's InertiaManager."""
    _manager_for(None, "inertia.share").share(key, value)


def share_request(key: str, value: Any) -> None:
    """Register a request-scoped shared prop on the active UnitScope."""
    _manager_for(None, "inertia.share_request").share_request(key, value)


def flash(key: str, value: Any, *, request: Request | None = None) -> None:
    """Flash an Inertia flash prop onto the active request's session."""
    req = _resolve_request("inertia.flash", request)
    _manager_for(req, "inertia.flash").flash(key, value, request=req)


def clear_history(*, request: Request | None = None) -> None:
    """Make the next Inertia page clear the browser's encrypted history.

    This happens by itself when another user signs in, or nobody is signed in any more.
    """
    req = _resolve_request("inertia.clear_history", request)
    if req.session is None:
        raise KaruError("inertia.clear_history() requires an active session on the request.")
    req.session.forget(HISTORY_OWNER_KEY)


def location(url: str, *, request: Request | None = None) -> Response:
    """Return a 409 X-Inertia-Location response (XHR) or 303 redirect (full visit)."""
    return location_response(url, request)
