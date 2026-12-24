"""CSRF token validation middleware with UTF-8 constant-time comparison."""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from urllib.parse import unquote

from karu._internal.errors import CSRFTokenMismatchError
from karu.middleware.base import Next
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

    async def _provided_token(self, r: Request) -> str | None:
        csrf_tok = r.headers.get("x-csrf-token")
        if csrf_tok:
            return csrf_tok.strip()
        xsrf_tok = r.headers.get("x-xsrf-token")
        if xsrf_tok:
            return unquote(xsrf_tok.strip())
        content_type = r.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            form = await r.form()
            raw = form.get("_token")
            return raw if isinstance(raw, str) and raw else None
        if content_type == "application/json" or content_type.endswith("+json"):
            try:
                payload = await r.json()
            except Exception:
                return None
            if isinstance(payload, dict):
                raw = payload.get("_token")
                return raw if isinstance(raw, str) and raw else None
        return None

    async def handle(self, r: Request, next: Next) -> Response:
        if r.method in _SAFE_METHODS or match_path_patterns(r.path, self._except):
            return await next(r)
        if isinstance(r.scope, dict) and r.scope.get(CSRF_SKIP_SCOPE_KEY) is True:
            return await next(r)  # set only by TestClient.without_csrf(); servers never do
        sess = r.session
        if sess is None:
            raise CSRFTokenMismatchError("CSRF token mismatch: no active session.")
        provided = await self._provided_token(r)
        expected = sess.token()
        if not provided or not hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            raise _mismatch(r)
        return await next(r)


def _mismatch(r: Request) -> CSRFTokenMismatchError:
    """Name the common cause: the browser/client sent no session cookie at all."""
    cfg = getattr(getattr(r.app, "config", None), "session", None)
    cookie = str(getattr(cfg, "cookie", "karu_session"))
    if cookie in r.cookies:
        return CSRFTokenMismatchError()
    values, reason = {"cookie": cookie}, "csrf-session-missing"
    if bool(getattr(cfg, "secure", False)) and not r.is_secure:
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
