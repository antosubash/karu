"""CSRF token validation middleware with UTF-8 constant-time comparison."""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from urllib.parse import unquote

from karu._internal.errors import CSRFTokenMismatchError
from karu._internal.hostpattern import matches_wildcard
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["ValidateCSRFToken"]

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _matches_path(path: str, patterns: Sequence[str]) -> bool:
    normalized = path.lstrip("/")
    for pattern in patterns:
        pat = pattern.strip().lstrip("/")
        if len(pat) > 1:
            pat = pat.rstrip("/")
        if (pat == "" and normalized == "") or (pat != "" and matches_wildcard(normalized, pat)):
            return True
    return False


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
        if r.method in _SAFE_METHODS or _matches_path(r.path, self._except):
            return await next(r)
        sess = r.session
        if sess is None:
            raise CSRFTokenMismatchError("CSRF token mismatch: no active session.")
        provided = await self._provided_token(r)
        expected = sess.token()
        if not provided or not hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            raise CSRFTokenMismatchError()
        return await next(r)
