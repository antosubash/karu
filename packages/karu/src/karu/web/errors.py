"""Error configuration, JSON/HTML error rendering, and secret-scrubbed debug pages."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from karu._internal.errors import (
    ClientDisconnectedError,
    HttpError,
    KaruError,
    TooManyAttemptsError,
    ValidationError,
)
from karu.i18n._translate import tr, translate_detail
from karu.web._debug_page import (
    SECRET_HEADERS,
    render_debug_html,
    render_prod_html,
    scrub_headers,
    scrub_secret_text,
)
from karu.web._error_views import (
    render_error_view,
    retry_url,
    server_error_message,
    visitor_message,
)
from karu.web.redirect import back as redirect_back
from karu.web.redirect import same_origin_referer
from karu.web.request import Request
from karu.web.response import Response, json_response

type ErrorReportHook = Callable[[BaseException, Request], Awaitable[Any] | Any]
type ErrorRenderHook = Callable[
    [Request, BaseException], Awaitable[Response | None] | Response | None
]

__all__ = [
    "SECRET_HEADERS",
    "Errors",
    "bad_render_result",
    "combine_error_renderers",
    "combine_error_reporters",
    "field_errors",
    "handle_error",
    "is_server_error",
    "public_error",
    "render_error",
    "report_error",
    "scrub_headers",
]


@dataclass(frozen=True, slots=True)
class Errors:
    """Application-level HTTP error reporting and rendering customization.

    Note: unmatched 404 responses and errors raised in global middleware (such as
    400 from TrustHosts) invoke ``render`` outside ``stacks.web``, so session
    and auth context are unavailable on those responses. ``HandleCORS`` returns
    preflight/rejection responses directly rather than raising through ``render``.
    """

    ignore: tuple[type[BaseException], ...] = ()
    report: ErrorReportHook | None = None
    render: ErrorRenderHook | None = None


def public_error(exc: BaseException) -> BaseException:
    """The ``HttpError`` that stands for ``exc`` in a response, or ``exc`` itself.

    Karu's errors that have an HTTP answer, such as a missing row, say so with ``http_error()``.
    Their own message can quote SQL and data, so it never reaches a response or an error view.
    """
    convert = getattr(type(exc), "http_error", None) if isinstance(exc, KaruError) else None
    return convert(exc) if convert is not None else exc


def is_server_error(exc: BaseException) -> bool:
    """True for unexpected exceptions and ``HttpError``s with a 5xx status."""
    exc = public_error(exc)
    return not isinstance(exc, HttpError) or exc.status_code >= 500


def field_errors(request: Request, exc: BaseException) -> dict[str, list[str]] | None:
    """The messages that a browser form shows for ``exc``, by field, or None for an error page.

    A ``ValidationError`` always has them. A lockout has them when it names a ``field`` and the
    request submitted something, since sending a ``GET`` back could loop.
    """
    if isinstance(exc, ValidationError):
        return exc.errors
    if (
        isinstance(exc, TooManyAttemptsError)
        and exc.field
        and request.method not in ("GET", "HEAD", "OPTIONS")
    ):
        return {exc.field: [translate_detail(exc)]}
    return None


def _is_bad_address(request: Request, exc: BaseException) -> bool:
    """Return True for a typed or linked ``GET``, which has no form to go back to.

    A redirect would then lead to a page that doesn't show what was wrong.
    """
    if not getattr(exc, "of_query", False) or request.is_inertia:
        return False
    if referer := same_origin_referer(request):
        return referer == request.full_url
    if request.headers.get("sec-fetch-site") in ("none", "cross-site"):  # typed, or a link
        return True
    # Without a Referer, a form on this page still shows in the session's last one.
    last = getattr(request.session, "previous_url", lambda: None)()
    if not last or last == request.full_url:
        return True
    return urlsplit(last).path != urlsplit(request.full_url).path


def render_error(
    request: Request,
    exc: BaseException,
    *,
    debug: bool = False,
) -> Response:
    """Render an exception into a JSON or HTML Response without leaking secrets."""
    from karu.auth.two_factor import TwoFactorRequiredError
    from karu.web.redirect import redirect as redirect_to

    exc = public_error(exc)
    if isinstance(exc, TwoFactorRequiredError):
        if request.expects_json():
            return json_response({"two_factor": True}, status=200)
        return redirect_to(exc.redirect_to, status=303)
    if isinstance(exc, HttpError):
        status = exc.status_code
        detail = translate_detail(exc)
        headers = exc.headers
    else:
        status = 500
        detail = tr("Internal Server Error")
        headers = {}

    is_inertia = request.is_inertia
    is_precog = bool(isinstance(exc, ValidationError) and getattr(exc, "precognitive", False))
    sess = request.session
    has_flash_session = sess is not None and callable(getattr(sess, "flash_errors", None))
    is_json_only = request._json_only
    errors = field_errors(request, exc)
    if (
        errors is not None
        and has_flash_session
        and not is_precog
        and ((is_inertia and not is_json_only) or not request.expects_json())
        and not _is_bad_address(request, exc)
    ):
        bag = getattr(exc, "bag", "default")
        if bag == "default":
            bag = request.headers.get("x-inertia-error-bag", "").strip() or bag
        sess.flash_errors(errors, bag=bag)
        old_input = getattr(exc, "old_input", None)
        if old_input and callable(getattr(sess, "flash_input", None)):
            sess.flash_input(old_input)
        resp = redirect_back(request).with_status(303)
        for k, v in headers.items():
            resp = resp.with_header(k, v)
        return resp

    if request.expects_json() or is_precog:
        if isinstance(exc, ValidationError):
            return json_response(
                {"message": detail, "errors": exc.errors},
                status=status,
                headers=headers,
            )
        payload: dict[str, Any] = {"message": detail}
        if debug and not isinstance(exc, HttpError):
            payload["exception"] = type(exc).__name__
            payload["message"] = scrub_secret_text(str(exc), request) or detail
        return json_response(payload, status=status, headers=headers)

    detail = visitor_message(exc) if isinstance(exc, HttpError) else server_error_message()
    # Expected 4xx answers need no traceback, also while developing.
    show_debug = debug and (not isinstance(exc, HttpError) or status >= 500)
    themed = None if show_debug else render_error_view(request, exc, status, detail)
    if themed is not None:
        resp = themed
    elif show_debug:
        resp = render_debug_html(request, exc, status, detail)
    else:
        retry = retry_url(request, status)
        resp = render_prod_html(status, detail, request=request, retry=retry)
    for k, v in headers.items():
        resp = resp.with_header(k, v)
    return resp


async def _invoke_report(hook: ErrorReportHook, exc: BaseException, request: Request) -> None:
    try:
        res = hook(exc, request)
        if inspect.isawaitable(res):
            await res
    except Exception as report_exc:
        await request.report(report_exc, phase="errors.report")


def combine_error_reporters(hooks: Sequence[ErrorReportHook]) -> ErrorReportHook | None:
    """Compose multiple ``Errors.report`` hooks so each runs isolated from failures in others."""
    items = tuple(hooks)
    if not items:
        return None
    if len(items) == 1:
        return items[0]

    async def _report_all(exc: BaseException, request: Request) -> None:
        for hook in items:
            await _invoke_report(hook, exc, request)

    return _report_all


async def report_error(
    request: Request, exc: BaseException, errors_cfg: Errors | None = None
) -> None:
    """Report a server error through ``Errors.report`` or the App's reporter, unless ignored."""
    if not is_server_error(exc) or (errors_cfg is not None and isinstance(exc, errors_cfg.ignore)):
        return
    if errors_cfg is None or errors_cfg.report is None:
        await request.report(exc, phase="http", method=request.method, path=request.path)
        return
    await _invoke_report(errors_cfg.report, exc, request)


def bad_render_result(rendered: object) -> TypeError:
    """The mistake of an ``Errors(render=...)`` hook that answers with no ``Response``."""
    return TypeError(
        f"Errors(render=...) returned {type(rendered).__name__} instead of a Response or None."
    )


async def _invoke_render(
    hook: ErrorRenderHook, request: Request, exc: BaseException
) -> Response | None:
    try:
        rendered = hook(request, exc)
        if inspect.isawaitable(rendered):
            rendered = await rendered
    except ClientDisconnectedError:
        raise
    except HttpError as raised:
        if raised is not exc:
            raise
        return None
    except Exception as render_exc:  # a broken hook must not hide later hooks or default output
        await request.report(render_exc, phase="errors.render")
        return None
    if isinstance(rendered, Response):
        return rendered
    if rendered is not None:
        await request.report(bad_render_result(rendered), phase="errors.render")
    return None


def combine_error_renderers(hooks: Sequence[ErrorRenderHook]) -> ErrorRenderHook | None:
    """Compose multiple ``Errors.render`` hooks, returning the first ``Response`` produced."""
    items = tuple(hooks)
    if not items:
        return None
    if len(items) == 1:
        return items[0]

    async def _render_first(request: Request, exc: BaseException) -> Response | None:
        for hook in items:
            rendered = await _invoke_render(hook, request, exc)
            if rendered is not None:
                return rendered
        return None

    return _render_first


async def _note_and_report(request: Request, exc: BaseException, errors_cfg: Errors | None) -> None:
    public = public_error(exc)
    if isinstance(public, HttpError) and public.reason:
        request.set_reason(public.reason)
    await report_error(request, exc, errors_cfg)


async def handle_error(
    request: Request,
    exc: BaseException,
    *,
    debug: bool = False,
    errors_cfg: Errors | None = None,
) -> Response:
    """Report ``exc``, then answer with ``Errors.render`` or, without one, ``render_error``.

    A render hook may raise an ``HttpError``, e.g. with ``abort(404)``, to answer with that error.
    """
    await _note_and_report(request, exc, errors_cfg)

    if errors_cfg is not None and errors_cfg.render is not None:
        try:
            rendered = await _invoke_render(errors_cfg.render, request, exc)
        except HttpError as raised:
            exc = raised
            await _note_and_report(request, exc, errors_cfg)
        else:
            if rendered is not None:
                return rendered

    return render_error(request, exc, debug=debug)
