"""CSRF token validation middleware with UTF-8 constant-time comparison."""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from urllib.parse import unquote

from karu._internal.errors import CSRFTokenMismatchError, PayloadTooLargeError
from karu._internal.json import decode_json
from karu._internal.security_log import LogLimit, log_warning
from karu.middleware.base import Next
from karu.web._json_size import check_json_values
from karu.web.form import match_path_patterns
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["CSRF_SKIP_SCOPE_KEY", "ValidateCSRFToken"]

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_SKIP_SCOPE_KEY = "karu.testing.skip_csrf"


class ValidateCSRFToken:
    """Validate CSRF token on unsafe methods using constant-time HMAC comparison."""

    def __init__(self, *, except_: Sequence[str] = ()) -> None:
        self._except: tuple[str, ...] = tuple(except_)
        self._cookie_warnings = LogLimit()

    async def _provided_token(self, request: Request) -> str | None:
        csrf_tok = request.headers.get("x-csrf-token")
        if csrf_tok:
            return csrf_tok.strip()
        xsrf_tok = request.headers.get("x-xsrf-token")
        if xsrf_tok:
            return unquote(xsrf_tok.strip())
        content_type = request.content_type
        if content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            form = await request.form()
            raw = form.get("_token")
            return raw if isinstance(raw, str) and raw else None
        if content_type == "application/json" or content_type.endswith("+json"):
            # Not request.json(): it runs the input transforms on every value of the body.
            try:
                body = await request.body()
                check_json_values(body, request.limits.max_values)
                payload = decode_json(body) if body else None
            except PayloadTooLargeError:
                raise
            except Exception:
                return None
            if isinstance(payload, dict):
                raw = payload.get("_token")
                return raw.strip() if isinstance(raw, str) and raw.strip() else None
        return None

    async def handle(self, request: Request, next: Next) -> Response:
        if request.method in _SAFE_METHODS or match_path_patterns(request.path, self._except):
            return await next(request)
        if isinstance(request.scope, dict) and request.scope.get(CSRF_SKIP_SCOPE_KEY) is True:
            return await next(request)  # set only by TestClient.without_csrf(); servers never do
        sess = request.session
        if sess is None:
            raise CSRFTokenMismatchError("CSRF token mismatch: no active session.")
        provided = await self._provided_token(request)
        expected = sess.token()
        if not provided or not hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            raise _mismatch(request, self._cookie_warnings)
        return await next(request)


def _mismatch(request: Request, warnings: LogLimit) -> CSRFTokenMismatchError:
    """Name the common cause: the browser/client sent no session cookie at all."""
    cfg = getattr(getattr(request.app, "config", None), "session", None)
    cookie = str(getattr(cfg, "cookie", "karu_session"))
    if cookie in request.cookies:
        return CSRFTokenMismatchError()
    app_cfg = getattr(getattr(request.app, "config", None), "app", None)
    if not getattr(app_cfg, "debug", False):
        # Cookie settings are for the developer: visitors get the plain message, the log the hint.
        logger = getattr(request.app, "logger", None)
        if logger is not None and (left_out := warnings.take()) is not None:
            log_warning(
                logger,
                "csrf.session_cookie_missing",
                cookie_name=cookie,
                hint="Check SESSION_SECURE_COOKIE, SameSite and the cookie domain.",
                refused_since_last_warning=left_out,
            )
        return CSRFTokenMismatchError(reason="csrf-session-missing")
    values, reason = {"cookie": cookie}, "csrf-session-missing"
    if bool(getattr(cfg, "secure", False)) and not request.is_secure:
        return CSRFTokenMismatchError(
            "CSRF token mismatch. The request carried no session cookie ({cookie}). "
            "SESSION_SECURE_COOKIE is true but this request is plain http, so the Secure "
            "session cookie is never sent back; use https or SESSION_SECURE_COOKIE=false locally.",
            values=values,
            reason=reason,
        )
    return CSRFTokenMismatchError(
        "CSRF token mismatch. The request carried no session cookie ({cookie}). "
        "Check that the client keeps cookies (SESSION_SECURE_COOKIE, SameSite, domain).",
        values=values,
        reason=reason,
    )
