"""Safe redirect validation and redirect response builders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from karu._internal.scope import current_unit

if TYPE_CHECKING:
    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["back", "is_safe_redirect", "redirect", "redirect_route"]


def is_safe_redirect(target: str, *, allowed_host: str | None = None) -> bool:
    """Return True only for safe relative paths or same-origin http(s) redirect targets."""
    if not target:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        return False
    stripped = target.strip()
    if not stripped or stripped.startswith(("//", "\\\\", "/\\", "\\/")):
        return False
    parsed = urlsplit(stripped)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if not parsed.netloc or "\\" in parsed.netloc:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        if allowed_host is None:
            return False
        return parsed.netloc.lower() == allowed_host.lower()
    if parsed.netloc:
        return False
    return stripped.startswith("/")


def redirect(
    url: str,
    *,
    status: int = 302,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Build an HTTP redirect response pointing to url."""
    from karu.web.response import Response, _make_headers

    hdrs = _make_headers(headers)
    hdrs["Location"] = url
    return Response(status=status, headers=hdrs, body=b"")


def redirect_route(
    name: str,
    *params: Any,
    status: int = 302,
    **named: Any,
) -> Response:
    """Redirect to a named route resolved from the active UnitScope's App."""
    unit = current_unit()
    if unit is None:
        raise RuntimeError("redirect_route() requires an active UnitScope.")
    app = unit.app
    urls_gen = getattr(app, "urls", None)
    if urls_gen is not None and callable(getattr(urls_gen, "route", None)):
        return redirect(str(urls_gen.route(name, *params, **named)), status=status)
    router = getattr(app, "router", None)
    if router is not None and callable(getattr(router, "url_for", None)):
        return redirect(str(router.url_for(name, *params, **named)), status=status)
    raise RuntimeError(f"Cannot resolve route {name!r}: active App has no urls or router.")


def back(r: Request, fallback: str = "/") -> Response:
    """Redirect to the request Referer when safe and same-origin, else fallback."""
    referer = r.headers.get("referer", "")
    if is_safe_redirect(referer, allowed_host=r.host):
        return redirect(referer)
    safe_fallback = fallback if is_safe_redirect(fallback, allowed_host=r.host) else "/"
    return redirect(safe_fallback)
