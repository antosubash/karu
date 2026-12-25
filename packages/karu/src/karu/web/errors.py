"""Error configuration, JSON/HTML error rendering, and secret-scrubbed debug pages."""

from __future__ import annotations

import html
import inspect
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from karu._internal.errors import ClientDisconnectedError, HttpError, ValidationError
from karu.i18n._translate import current_locale, tr, translate_detail
from karu.log.scrubber import REDACTED, is_refused_secret, is_secret_key, scrub_value
from karu.web._error_views import render_error_view
from karu.web.redirect import back as redirect_back
from karu.web.redirect import is_safe_redirect
from karu.web.request import Request
from karu.web.response import Response, json_response
from karu.web.response import html as html_response

type ErrorReportHook = Callable[[BaseException, Request], Awaitable[Any] | Any]
type ErrorRenderHook = Callable[
    [Request, BaseException], Awaitable[Response | None] | Response | None
]

SECRET_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "proxy-authorization",
        "x-api-key",
        "x-auth-token",
        "x-csrf-token",
    }
)

__all__ = [
    "SECRET_HEADERS",
    "Errors",
    "handle_error",
    "is_server_error",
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


def is_server_error(exc: BaseException) -> bool:
    """True for unexpected exceptions and ``HttpError``s with a 5xx status."""
    return not isinstance(exc, HttpError) or exc.status_code >= 500


def scrub_headers(headers: Any) -> list[tuple[str, str]]:
    """Return header (name, value) pairs with sensitive values replaced by [REDACTED]."""
    scrubbed: list[tuple[str, str]] = []
    for key, val in headers.items():
        lowered = str(key).lower()
        if lowered in SECRET_HEADERS or is_secret_key(lowered) or is_refused_secret(val):
            scrubbed.append((str(key), REDACTED))
        else:
            scrubbed.append((str(key), str(val)))
    return scrubbed


def _scrub_secret_text(text: str, headers: Any) -> str:
    cleaned = str(scrub_value(text))
    for key, val in headers.items():
        lowered = str(key).lower()
        if (lowered in SECRET_HEADERS or is_secret_key(lowered)) and val:
            cleaned = cleaned.replace(str(val), REDACTED)
    return cleaned


def _render_prod_html(status: int, detail: str) -> Response:
    safe_detail = html.escape(detail, quote=True)
    body = (
        "<!doctype html>"
        f'<html lang="{current_locale()}"><head><meta charset="utf-8">'
        f"<title>{status} — {safe_detail}</title></head>"
        f"<body><h1>{status}</h1><p>{safe_detail}</p></body></html>"
    )
    return html_response(body, status=status)


def _render_debug_html(
    request: Request,
    exc: BaseException,
    status: int,
    detail: str,
) -> Response:
    exc_name = html.escape(type(exc).__name__, quote=True)
    raw_msg = _scrub_secret_text(str(exc), request.headers)
    safe_msg = html.escape(raw_msg, quote=True)
    safe_detail = html.escape(detail, quote=True)
    safe_method = html.escape(request.method, quote=True)
    safe_path = html.escape(request.path, quote=True)
    raw_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    safe_tb = html.escape(_scrub_secret_text(raw_tb, request.headers), quote=True)

    header_rows = "".join(
        f"<tr><th>{html.escape(k, quote=True)}</th><td>{html.escape(v, quote=True)}</td></tr>"
        for k, v in scrub_headers(request.headers)
    )
    body = (
        "<!doctype html>"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>{status} {exc_name}</title></head><body>"
        f"<h1>{status} — {exc_name}</h1>"
        f"<p>{safe_msg or safe_detail}</p>"
        f"<p><strong>Request:</strong> {safe_method} {safe_path}</p>"
        f"<pre>{safe_tb}</pre>"
        f"<h2>Headers</h2><table>{header_rows}</table>"
        "</body></html>"
    )
    return html_response(body, status=status)


def _is_bad_address(request: Request, exc: ValidationError) -> bool:
    """Return True for a typed or linked ``GET``, which has no form to go back to.

    A redirect would then lead to a page that doesn't show what was wrong.
    """
    if not getattr(exc, "of_query", False) or request.is_inertia:
        return False
    scheme = "https" if request.is_secure else "http"
    referer = request.headers.get("referer", "")
    if is_safe_redirect(referer, allowed_host=request.host, allowed_scheme=scheme):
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
    if (
        isinstance(exc, ValidationError)
        and has_flash_session
        and not is_precog
        and ((is_inertia and not is_json_only) or not request.expects_json())
        and not _is_bad_address(request, exc)
    ):
        bag = exc.bag
        if bag == "default":
            bag = request.headers.get("x-inertia-error-bag", "").strip() or bag
        sess.flash_errors(exc.errors, bag=bag)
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
            payload["message"] = _scrub_secret_text(str(exc), request.headers) or detail
        return json_response(payload, status=status, headers=headers)

    show_debug = debug and (not isinstance(exc, HttpError) or status >= 500)
    themed = None if show_debug else render_error_view(request, exc, status, detail)
    if themed is not None:
        resp = themed
    elif debug:
        resp = _render_debug_html(request, exc, status, detail)
    else:
        resp = _render_prod_html(status, detail)
    for k, v in headers.items():
        resp = resp.with_header(k, v)
    return resp


async def report_error(
    request: Request, exc: BaseException, errors_cfg: Errors | None = None
) -> None:
    """Report a server error through ``Errors.report`` or the App's reporter, unless ignored."""
    if not is_server_error(exc) or (errors_cfg is not None and isinstance(exc, errors_cfg.ignore)):
        return
    if errors_cfg is None or errors_cfg.report is None:
        await request.report(exc, phase="http", method=request.method, path=request.path)
        return
    try:
        res = errors_cfg.report(exc, request)
        if inspect.isawaitable(res):
            await res
    except Exception as report_exc:
        await request.report(report_exc, phase="errors.report")


async def _note_and_report(request: Request, exc: BaseException, errors_cfg: Errors | None) -> None:
    if isinstance(exc, HttpError) and exc.reason:
        request.set_reason(exc.reason)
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
            rendered = errors_cfg.render(request, exc)
            if inspect.isawaitable(rendered):
                rendered = await rendered
        except ClientDisconnectedError:
            raise
        except HttpError as raised:
            if raised is not exc:
                exc = raised
                await _note_and_report(request, exc, errors_cfg)
        except Exception as render_exc:  # a broken hook must not replace the error response
            await request.report(render_exc, phase="errors.render")
        else:
            if isinstance(rendered, Response):
                return rendered

    return render_error(request, exc, debug=debug)
