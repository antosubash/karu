"""Internal ASGI lifespan, request-ID, reporter/tracer, and hook execution helpers."""

from __future__ import annotations

import contextlib
import inspect
import re
import secrets
from collections.abc import Awaitable, Callable, Collection
from typing import Any

from starlette.datastructures import Headers, MutableHeaders

from karu._internal.hostpattern import parse_digits
from karu._internal.protocols import ErrorReporterProtocol, TelemetryTracer
from karu._internal.routepattern import normalize_uri
from karu.log.scrubber import scrub_value
from karu.web.body import ASGIReceive
from karu.web.conditional import cache_directives
from karu.web.request import LifecycleHook, Request
from karu.web.response import Response, is_html
from karu.web.send import ASGISend

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

__all__ = [
    "ensure_security_headers",
    "extract_http_headers",
    "handle_lifespan",
    "has_nul",
    "is_api_path",
    "keep_cookies_private",
    "keep_private_page_unstored",
    "log_access",
    "parse_content_length",
    "resolve_proxy_context",
    "resolve_reporter",
    "resolve_request_id",
    "resolve_tracer",
    "run_hook",
]


def resolve_proxy_context(
    proxies: Any,
    scope: dict[str, Any],
    *,
    scheme: str | None = None,
) -> tuple[Headers, str, bool, str]:
    """Strip untrusted forwarded headers and resolve (headers, ip, is_secure, host)."""
    raw_headers = scope.get("headers", [])
    if not isinstance(raw_headers, list):
        raw_headers = list(raw_headers)
    client = scope.get("client")
    client_addr = str(client[0]) if client else ""
    raw_scheme = scheme if scheme is not None else str(scope.get("scheme", "http"))
    fast = getattr(proxies, "apply_fast", None)
    if fast is not None:
        result = fast(client_addr, raw_scheme, raw_headers)
        if result is not None:
            ip, is_secure, host = result
            return Headers(raw=raw_headers), ip, is_secure, host
    mutable_headers = Headers(raw=raw_headers).mutablecopy()
    ip, is_secure, host = proxies.apply(client_addr, raw_scheme, mutable_headers)
    return Headers(raw=mutable_headers.raw), ip, is_secure, host


def is_api_path(path: str, api_prefix: str | None) -> bool:
    """Return True when path matches or lies under a configured non-root api_prefix."""
    if not api_prefix:
        return False
    norm = normalize_uri(api_prefix)
    if norm == "/":
        return False
    return path == norm or path.startswith(f"{norm}/")


def has_nul(path: str, query_string: bytes) -> bool:
    """Whether a path or query holds a NUL character, which PostgreSQL text can't store."""
    return "\x00" in path or b"%00" in query_string or b"\x00" in query_string


def ensure_security_headers(resp: Response) -> Response:
    """Attach default security headers when absent (used on outer error safety nets)."""
    added: list[tuple[bytes, bytes]] = []
    if "x-frame-options" not in resp.headers:
        added.append((b"x-frame-options", b"SAMEORIGIN"))
    if "x-content-type-options" not in resp.headers:
        added.append((b"x-content-type-options", b"nosniff"))
    if not added:
        return resp
    return resp._clone(headers=MutableHeaders(raw=[*resp.headers.raw, *added]))


def keep_private_page_unstored(request: Request, resp: Response) -> Response:
    """Keep a signed-in user's HTML page out of the browser's cache.

    The Back button shows cached pages without asking the server, also after a logout. A handler
    that sets ``Cache-Control`` decides for itself; ``private`` alone is what Karu adds.
    """
    if (
        not is_html(resp)
        or resp.headers.get("cache-control", "private") != "private"
        or request.user() is None
    ):
        return resp
    return resp.with_header("Cache-Control", "no-store")


def keep_cookies_private(resp: Response) -> Response:
    """Mark a response that sets cookies ``private``.

    A shared cache may store ``Set-Cookie`` with the response, even without a ``Cache-Control``
    header, and would then hand one visitor's session to the next.
    """
    if not resp.cookies and "set-cookie" not in resp.headers:
        return resp
    return mark_private(resp)


def drop_cdn_headers(resp: Response) -> Response:
    """Remove what tells a CDN to keep a response, whatever ``Cache-Control`` says."""
    changed = False
    kept: list[tuple[bytes, bytes]] = []
    for key, value in resp.headers.raw:
        name = key.decode("latin-1").lower()
        if name.endswith("cdn-cache-control") or name == "x-accel-expires":
            changed = True
            continue
        if name == "surrogate-control" and b"max-age" in value.lower():
            # Other directives, such as content="ESI/1.0", turn on page assembly.
            changed = True
            parts = (part.strip() for part in value.split(b","))
            value = b", ".join(p for p in parts if not p.lower().startswith(b"max-age"))
            if not value:
                continue
        kept.append((key, value))
    return resp._clone(headers=MutableHeaders(raw=kept)) if changed else resp


def mark_private(resp: Response) -> Response:
    """Keep shared caches away from a response that was made for one visitor."""
    resp = drop_cdn_headers(resp)
    directives = cache_directives(", ".join(resp.headers.getlist("cache-control")))
    # private="Field" only covers that field, so it is no protection for the cookie
    if directives.get("private") == "" or "no-store" in directives:
        return resp
    kept = [
        f"{name}={arg}" if arg else name
        for name, arg in directives.items()
        if name not in ("public", "private", "s-maxage")
    ]
    return resp.with_header("Cache-Control", ", ".join(["private", *kept]))


def log_access(
    app: Any,
    req: Request,
    status: int,
    ms: float,
    rid: str,
    *,
    access_level: str = "",
) -> None:
    """Emit a structured HTTP access log line to the App's logger."""
    app_logger = getattr(app, "logger", None)
    if app_logger is None:
        return
    level = access_level.strip().lower()
    if level == "off":
        return
    log_fn = app_logger.debug if level == "debug" else app_logger.info
    with contextlib.suppress(Exception):
        log_fn(
            "http.request",
            method=req.method,
            path=req.path,
            status=status,
            duration_ms=round(ms, 3),
            request_id=rid,
        )


def extract_http_headers(
    headers: Headers, *, ignore_incoming: bool = False
) -> tuple[str, bool, int | None, str | None]:
    """Extract (request_id, is_upload, content_length, traceparent) in one scan of headers.raw."""
    raw_rid: bytes | None = None
    raw_ct: bytes | None = None
    raw_cl: bytes | None = None
    raw_tp: bytes | None = None
    for name, value in headers.raw:
        if name == b"x-request-id" and raw_rid is None:
            raw_rid = value
        elif name == b"content-type" and raw_ct is None:
            raw_ct = value
        elif name == b"content-length" and raw_cl is None:
            raw_cl = value
        elif not ignore_incoming and name == b"traceparent" and raw_tp is None:
            raw_tp = value

    if raw_rid is not None:
        candidate = raw_rid.decode("latin-1").strip()
        request_id = candidate if _REQUEST_ID_RE.match(candidate) else secrets.token_hex(16)
    else:
        request_id = secrets.token_hex(16)

    if raw_ct is not None:
        ct_str = raw_ct.decode("latin-1")
        is_upload = ct_str.split(";", 1)[0].strip().lower() == "multipart/form-data"
    else:
        is_upload = False

    content_length: int | None = None
    if raw_cl is not None:
        content_length = parse_digits(raw_cl.decode("latin-1").strip())

    traceparent = raw_tp.decode("latin-1") if raw_tp is not None else None
    return request_id, is_upload, content_length, traceparent


def resolve_request_id(headers: Headers) -> str:
    """Reuse a validated ASCII X-Request-Id or generate a 128-bit hex token."""
    incoming = headers.get("x-request-id", "").strip()
    return incoming if incoming and _REQUEST_ID_RE.match(incoming) else secrets.token_hex(16)


def parse_content_length(headers: Headers) -> int | None:
    """Parse a non-negative integer Content-Length header if present."""
    return parse_digits(headers.get("content-length", "").strip())


def resolve_reporter(app: Any) -> ErrorReporterProtocol | None:
    reporter = getattr(app, "error_reporter", None)
    return reporter if isinstance(reporter, ErrorReporterProtocol) else None


def resolve_tracer(app: Any) -> TelemetryTracer:
    from karu.tracing.context import resolve_app_tracer

    return resolve_app_tracer(app)


async def run_hook(
    fn: LifecycleHook,
    reporter: ErrorReporterProtocol | None,
    phase: str,
) -> None:
    """Invoke a sync or async lifecycle hook, reporting exceptions without raising."""
    try:
        result = fn()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        if reporter is not None:
            with contextlib.suppress(Exception):
                await reporter.report(exc, phase=phase)


async def handle_lifespan(
    receive: ASGIReceive,
    send: ASGISend,
    startup: Callable[[], Awaitable[None]] | None,
    shutdown: Callable[[], Awaitable[None]] | None,
    *,
    secret_keys: Collection[str] = (),
) -> None:
    """Handle ASGI lifespan.startup and lifespan.shutdown messages.

    Servers print the message of a failure, so it is redacted.
    """

    def failed(event: str, exc: Exception) -> dict[str, Any]:
        message = scrub_value(str(exc), extra_secret_keys=secret_keys)
        return {"type": f"lifespan.{event}.failed", "message": message}

    while True:
        msg_type = (await receive()).get("type")
        if msg_type == "lifespan.startup":
            try:
                if startup is not None:
                    await startup()
            except Exception as exc:
                await send(failed("startup", exc))
                return
            await send({"type": "lifespan.startup.complete"})
        elif msg_type == "lifespan.shutdown":
            try:
                if shutdown is not None:
                    await shutdown()
            except Exception as exc:
                await send(failed("shutdown", exc))
                return
            await send({"type": "lifespan.shutdown.complete"})
            return
