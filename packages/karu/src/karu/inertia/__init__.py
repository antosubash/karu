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
    validate_inertia_location,
)
from karu.inertia.ssr import SSRClient, SSRResponse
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


def _require_manager(caller: str) -> InertiaManager:
    app = require_app(caller)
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
    mgr = get_attr_without_masking(req.app, "inertia") if req.app is not None else None
    if not isinstance(mgr, InertiaManager):
        mgr = _require_manager("inertia.render")
    return await mgr.render(req, component, props, status=status, head=head, view_data=view_data)


async def render_page(page: Page, *, request: Request | None = None) -> Response:
    """Render an Inertia Page descriptor using the active App's InertiaManager."""
    req = _resolve_request("inertia.render_page", request)
    mgr = get_attr_without_masking(req.app, "inertia") if req.app is not None else None
    if not isinstance(mgr, InertiaManager):
        mgr = _require_manager("inertia.render_page")
    return await mgr.render_page(req, page)


def share(key: str, value: Any) -> None:
    """Register an app-scoped shared prop on the active App's InertiaManager."""
    _require_manager("inertia.share").share(key, value)


def share_request(key: str, value: Any) -> None:
    """Register a request-scoped shared prop on the active UnitScope."""
    _require_manager("inertia.share_request").share_request(key, value)


def flash(key: str, value: Any, *, request: Request | None = None) -> None:
    """Flash an Inertia flash prop onto the active request's session."""
    req = _resolve_request("inertia.flash", request)
    mgr = get_attr_without_masking(req.app, "inertia") if req.app is not None else None
    if not isinstance(mgr, InertiaManager):
        mgr = _require_manager("inertia.flash")
    mgr.flash(key, value, request=req)


def location(url: str, *, request: Request | None = None) -> Response:
    """Return a 409 X-Inertia-Location response (XHR) or 303 redirect (full visit)."""
    unit = current_unit()
    req = request if request is not None else (unit.request if unit is not None else None)
    mgr = (
        get_attr_without_masking(req.app, "inertia")
        if req is not None and req.app is not None
        else None
    )
    if isinstance(mgr, InertiaManager):
        return mgr.location(url, request=req)
    safe_url = validate_inertia_location(url)
    if req is not None and req.headers.get("x-inertia", "").lower() == "true":
        return (
            Response(status=409, body=b"")
            .with_header("X-Inertia-Location", safe_url)
            .with_vary("X-Inertia")
        )
    from karu.web.response import redirect

    return redirect(safe_url, status=303).with_vary("X-Inertia")
