"""Safe redirect validation and redirect response builders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from karu._internal.scope import current_unit, get_attr_without_masking

if TYPE_CHECKING:
    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["back", "is_safe_redirect", "redirect", "redirect_route"]


def _normalize_origin(scheme: str, netloc: str) -> tuple[str, str, int] | None:
    norm_scheme = scheme.lower()
    if norm_scheme not in ("http", "https") or not netloc or "\\" in netloc:
        return None
    try:
        parsed = urlsplit(f"{norm_scheme}://{netloc}")
        port = parsed.port
    except ValueError:
        return None
    if parsed.path or parsed.query or parsed.fragment:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        return None
    effective_port = port if port is not None else (443 if norm_scheme == "https" else 80)
    return (norm_scheme, hostname, effective_port)


def is_safe_redirect(
    target: str,
    *,
    allowed_host: str | None = None,
    allowed_scheme: str | None = None,
) -> bool:
    """Return True only for safe relative paths or same-origin http(s) redirect targets."""
    if not target:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        return False
    stripped = target.strip()
    if not stripped or stripped.startswith(("//", "\\\\", "/\\", "\\/")):
        return False
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        return False
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if not parsed.netloc or "\\" in parsed.netloc:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        if allowed_host is None:
            return False
        target_origin = _normalize_origin(parsed.scheme, parsed.netloc)
        expected_scheme = allowed_scheme if allowed_scheme is not None else parsed.scheme
        allowed_origin = _normalize_origin(expected_scheme, allowed_host)
        return target_origin is not None and target_origin == allowed_origin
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
        raise RuntimeError(
            "redirect_route() requires an active UnitScope; wrap the call in "
            "`async with app.scope(): ...` or call it from a request handler."
        )
    app = unit.app
    urls_gen = get_attr_without_masking(app, "urls")
    if urls_gen is not None and callable(getattr(urls_gen, "route", None)):
        return redirect(str(urls_gen.route(name, *params, **named)), status=status)
    router = getattr(app, "router", None)
    if router is not None and callable(getattr(router, "url_for", None)):
        return redirect(str(router.url_for(name, *params, **named)), status=status)
    raise RuntimeError(f"Cannot resolve route {name!r}: active App has no urls or router.")


def back(request: Request, fallback: str = "/") -> Response:
    """Redirect to safe same-origin Referer, session previous URL, or fallback."""
    scheme = "https" if request.is_secure else "http"
    referer = request.headers.get("referer", "")
    if is_safe_redirect(referer, allowed_host=request.host, allowed_scheme=scheme):
        return redirect(referer)
    sess = getattr(request, "session", None)
    prev_fn = getattr(sess, "previous_url", None) if sess is not None else None
    if callable(prev_fn):
        prev_url = prev_fn()
        if isinstance(prev_url, str) and is_safe_redirect(
            prev_url, allowed_host=request.host, allowed_scheme=scheme
        ):
            return redirect(prev_url)
    safe_fallback = (
        fallback
        if is_safe_redirect(fallback, allowed_host=request.host, allowed_scheme=scheme)
        else "/"
    )
    return redirect(safe_fallback)
