"""Inertia v3 middleware handling version checks, 303 redirects, Vary, and error pages."""

from __future__ import annotations

import inspect
from dataclasses import replace
from typing import Any

from karu._internal.errors import (
    ClientDisconnectedError,
    CSRFTokenMismatchError,
    HttpError,
)
from karu._internal.scope import get_attr_without_masking
from karu.i18n._translate import tr, translate_detail
from karu.inertia.page import relative_url
from karu.inertia.render import InertiaManager, location_response
from karu.middleware.base import Next
from karu.web._error_views import retry_url, visitor_message
from karu.web.errors import (
    Errors,
    bad_render_result,
    field_errors,
    handle_error,
    public_error,
)
from karu.web.redirect import back as redirect_back
from karu.web.redirect import is_safe_redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["InertiaMiddleware"]

_REDIRECT_303_METHODS: frozenset[str] = frozenset({"PUT", "PATCH", "DELETE"})
# A bare 403 or 404, a policy's refusal, and a row that isn't there.
_USUAL_REFUSALS: frozenset[str] = frozenset(
    {"Forbidden", "Not Found", "This action is unauthorized.", "{model} not found."}
)
_SAFE_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})


def _has_return_target(request: Request) -> bool:
    """Whether ``back(request)`` has a safe same-origin form page to return to."""
    scheme = "https" if request.is_secure else "http"
    referer = request.headers.get("referer", "")
    if is_safe_redirect(referer, allowed_host=request.host, allowed_scheme=scheme):
        return True
    sess = request.session
    prev_fn = getattr(sess, "previous_url", None) if sess is not None else None
    if callable(prev_fn):
        prev_url = prev_fn()
        return isinstance(prev_url, str) and is_safe_redirect(
            prev_url, allowed_host=request.host, allowed_scheme=scheme
        )
    return False


def _refusal(request: Request, exc: BaseException, answer: HttpError) -> tuple[str, str] | None:
    """The error key and message for a form or button that goes back to its page.

    An error page would take the visitor away from what they were doing, so an expired token and
    a conflict, such as deleting what other records still need, are said on the page itself.
    """
    if isinstance(answer, CSRFTokenMismatchError):
        refused = ("_csrf", translate_detail(answer))
    elif answer.status_code != 409:
        return None
    elif getattr(exc, "is_foreign_key", False) and request.method == "DELETE":
        refused = ("_conflict", tr("Other records still need this one, so it can't be deleted."))
    else:
        refused = ("_conflict", visitor_message(answer))
    if (
        request.is_inertia
        and not request._json_only
        and request.method not in _SAFE_METHODS
        and callable(getattr(request.session, "flash_errors", None))
        and _has_return_target(request)
    ):
        return refused
    return None


def _back_with(
    mgr: InertiaManager, request: Request, answer: HttpError, key: str, message: str
) -> Response:
    """Send the visitor back to the page, with ``message`` as a form error and a flash."""
    bag = request.headers.get("x-inertia-error-bag", "").strip() or "default"
    sess: Any = request.session
    sess.flash_errors({key: [message]}, bag=bag)
    mgr.flash("error", message, request=request)
    response = redirect_back(request).with_status(303)
    for name, value in answer.headers.items():
        response = response.with_header(name, value)
    return response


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

        if request.is_inertia and request.method == "GET" and mgr is not None:
            version = mgr.version()
            if version and request.headers.get("x-inertia-version", "") != version:
                return self._reload_for(version, request)

        try:
            resp = await next(request)
        except Exception as raised_exc:
            exc = public_error(raised_exc)
            if not isinstance(exc, HttpError):
                raise
            if (
                not self._render_errors
                or mgr is None
                or exc.status_code < 400
                or field_errors(request, exc) is not None  # shown on the form, not on a page
                or (request.expects_json() and not request.is_inertia)
            ):
                raise
            resp = (await self._error_response(mgr, request, raised_exc)).with_vary("X-Inertia")

        if request.is_inertia and request.method in _REDIRECT_303_METHODS and resp.status == 302:
            resp = resp.with_status(303)

        if (
            request.is_inertia
            or resp.headers.get("x-inertia", "").lower() == "true"
            or 300 <= resp.status < 400
        ):
            resp = resp.with_vary("X-Inertia")
        return resp

    @staticmethod
    def _reload_for(version: str, request: Request) -> Response:
        """Make the client load the page in full, which picks up the new assets."""
        sess = request.session
        if sess is not None:
            sess.reflash()
        request.set_reason("inertia-version-mismatch")
        resp = location_response(request.root + relative_url(request), request)
        # The version tells the client why, so a background reload can skip the full page load.
        return resp.with_header("X-Inertia-Version", version)

    @classmethod
    async def _error_response(
        cls, mgr: InertiaManager, request: Request, exc: Exception, *, use_hook: bool = True
    ) -> Response:
        """Report and render ``exc`` as usual, with the Error page in place of the default one."""
        app = request.app
        errors = getattr(app, "_errors", None) or Errors()
        hook = errors.render if use_hook else None

        async def render(request: Request, error: BaseException) -> Response:
            if hook is not None:
                custom: Any = None
                try:
                    custom = hook(request, error)
                    if inspect.isawaitable(custom):
                        custom = await custom
                except ClientDisconnectedError:
                    raise
                except HttpError as raised:  # the hook answers with another error
                    if raised is not exc:
                        if field_errors(request, raised) is not None:
                            raise
                        return await cls._error_response(mgr, request, raised, use_hook=False)
                except Exception as broken:  # a broken hook must not replace the Error page
                    await request.report(broken, phase="errors.render")
                if isinstance(custom, Response):
                    return custom
                if custom is not None:
                    await request.report(bad_render_result(custom), phase="errors.render")
            public = public_error(exc)
            answer = public if isinstance(public, HttpError) else HttpError()
            if (refused := _refusal(request, exc, answer)) is not None:
                return _back_with(mgr, request, answer, *refused)
            message = visitor_message(answer)
            if (
                answer.status_code in (403, 404)
                # Only in place of Karu's usual sentences: an app's own message says more.
                and answer.template in _USUAL_REFUSALS
                and request.method == "GET"
                and request.headers.get("x-inertia-partial-component")
            ):
                # A page that is already open asked for its data again, as a live prop does.
                message = tr("You don't have access to this page, or it was removed.")
            props = {"status": answer.status_code, "message": message}
            if (retry := retry_url(request, answer.status_code)) is not None:
                props["retry_url"] = retry
            resp = await mgr.render(
                request,
                mgr.error_component,
                props,
                status=answer.status_code,
            )
            for key, val in answer.headers.items():
                resp = resp.with_header(key, val)
            return resp

        return await handle_error(
            request,
            exc,
            debug=app is not None and app.config.app.debug,
            errors_cfg=replace(errors, render=render),
        )
