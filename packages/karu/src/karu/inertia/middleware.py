"""Inertia v3 middleware handling version checks, 303 redirects, Vary, and error pages."""

from __future__ import annotations

from karu._internal.errors import HttpError
from karu._internal.scope import get_attr_without_masking
from karu.i18n._translate import translate_detail
from karu.inertia.render import InertiaManager, validate_inertia_location
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["InertiaMiddleware"]

_INERTIA_ERROR_STATUSES: frozenset[int] = frozenset({403, 404, 419, 500, 503})
_REDIRECT_303_METHODS: frozenset[str] = frozenset({"PUT", "PATCH", "DELETE"})


def _ensure_vary_inertia(resp: Response) -> Response:
    return resp.with_vary("X-Inertia")


class InertiaMiddleware:
    """Enforce Inertia v3 protocol headers, asset version reloads, and 303 redirects."""

    def __init__(
        self,
        manager: InertiaManager | None = None,
        *,
        render_errors: bool = False,
    ) -> None:
        self._manager = manager
        self._render_errors = render_errors

    def _resolve_manager(self, request: Request) -> InertiaManager | None:
        if self._manager is not None:
            return self._manager
        mgr = get_attr_without_masking(request.app, "inertia") if request.app is not None else None
        return mgr if isinstance(mgr, InertiaManager) else None

    async def handle(self, request: Request, next: Next) -> Response:
        mgr = self._resolve_manager(request)
        is_inertia = request.headers.get("x-inertia", "").lower() == "true"

        if is_inertia and request.method == "GET" and mgr is not None:
            current_version = mgr.version()
            req_version = request.headers.get("x-inertia-version", "")
            if current_version and req_version != current_version:
                sess = getattr(request, "session", None)
                if sess is not None and callable(getattr(sess, "reflash", None)):
                    sess.reflash()
                request.set_reason("inertia-version-mismatch")
                target = validate_inertia_location(request.full_url)
                return _ensure_vary_inertia(
                    Response(status=409, body=b"").with_header("X-Inertia-Location", target)
                )

        try:
            resp = await next(request)
        except HttpError as exc:
            if (
                self._render_errors
                and mgr is not None
                and exc.status_code in _INERTIA_ERROR_STATUSES
                and (is_inertia or not request.expects_json())
            ):
                if exc.reason and request.reason is None:
                    request.set_reason(exc.reason)
                resp = await mgr.render(
                    request,
                    mgr.error_component,
                    {"status": exc.status_code, "message": translate_detail(exc)},
                    status=exc.status_code,
                )
                for key, val in exc.headers.items():
                    resp = resp.with_header(key, val)
                return _ensure_vary_inertia(resp)
            raise

        if is_inertia and request.method in _REDIRECT_303_METHODS and resp.status == 302:
            resp = resp.with_status(303)

        if (
            is_inertia
            or resp.headers.get("x-inertia", "").lower() == "true"
            or 300 <= resp.status < 400
        ):
            resp = _ensure_vary_inertia(resp)
        return resp
