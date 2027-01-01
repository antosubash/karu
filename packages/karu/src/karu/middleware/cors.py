"""Strict custom CORS middleware with fail-fast boot validation and zero origin reflection."""

from __future__ import annotations

import re
from collections.abc import Sequence

from karu._internal.hostpattern import parse_origin
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response, no_content, text

__all__ = ["HandleCORS"]


def _normalize_origin(origin: str) -> tuple[str, str, int] | str:
    """Fill in the default port of an http(s) origin; keep ``*``, ``null`` and app schemes."""
    return parse_origin(origin) or origin.strip().rstrip("/").lower()


class HandleCORS:
    """Custom CORS handler avoiding arbitrary origin reflection and wildcard+credentials bugs."""

    def __init__(
        self,
        *,
        paths: Sequence[str] = ("api/*",),
        allowed_origins: Sequence[str] = (),
        allowed_origin_patterns: Sequence[str] = (),
        allowed_methods: Sequence[str] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"),
        allowed_headers: Sequence[str] = (
            "Content-Type",
            "Authorization",
            "X-CSRF-TOKEN",
            "X-Requested-With",
        ),
        exposed_headers: Sequence[str] = (),
        max_age: int = 0,
        allow_credentials: bool = False,
    ) -> None:
        self.paths: tuple[str, ...] = tuple(paths)
        self.allowed_origins: tuple[str, ...] = tuple(allowed_origins)
        self.allowed_origin_patterns: tuple[str, ...] = tuple(allowed_origin_patterns)
        self.allowed_methods: tuple[str, ...] = tuple(m.upper() for m in allowed_methods)
        self.allowed_headers: tuple[str, ...] = tuple(allowed_headers)
        self.exposed_headers: tuple[str, ...] = tuple(exposed_headers)
        self.max_age: int = max_age
        self.allow_credentials: bool = allow_credentials
        self._compiled_patterns: tuple[re.Pattern[str], ...] = self._try_compile_patterns()
        self._normalized_origins: frozenset[tuple[str, str, int] | str] = frozenset(
            _normalize_origin(o) for o in self.allowed_origins
        )

    def _try_compile_patterns(self) -> tuple[re.Pattern[str], ...]:
        compiled: list[re.Pattern[str]] = []
        for pattern in self.allowed_origin_patterns:
            try:
                compiled.append(re.compile(pattern))
            except re.error:
                continue
        return tuple(compiled)

    def validate(self) -> None:
        """Fail fast on insecure CORS configuration or invalid regex origin patterns."""
        if self.allow_credentials:
            if "*" in self._normalized_origins:
                raise ValueError(
                    "Invalid CORS configuration: allow_credentials=True cannot be used with "
                    "wildcard '*' in allowed_origins."
                )
            if not self._normalized_origins and not self.allowed_origin_patterns:
                raise ValueError(
                    "Invalid CORS configuration: allow_credentials=True requires explicit "
                    "allowed_origins or allowed_origin_patterns."
                )
        for pattern in self.allowed_origin_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid CORS origin pattern {pattern!r}: {exc}") from exc

    def _matches_path(self, request: Request) -> bool:
        return bool(self.paths) and request.is_(*self.paths)

    def _match_origin(self, origin: str) -> str | None:
        if not origin:
            return None
        normalized = _normalize_origin(origin)
        if "*" in self._normalized_origins and not self.allow_credentials:
            return "*"
        if normalized in self._normalized_origins:
            return origin
        for compiled in self._compiled_patterns:
            if compiled.fullmatch(origin) is not None:
                return origin
        return None

    def _is_preflight(self, request: Request) -> bool:
        return request.method == "OPTIONS" and bool(
            request.headers.get("access-control-request-method")
        )

    def _apply_common_vary(self, resp: Response, *, preflight: bool) -> Response:
        resp = resp.with_vary("Origin")
        if preflight:
            resp = resp.with_vary("Access-Control-Request-Method")
            resp = resp.with_vary("Access-Control-Request-Headers")
        return resp

    def _handle_preflight(self, request: Request, origin: str) -> Response:
        matched = self._match_origin(origin) if origin else None
        if matched is None:
            resp = text("CORS origin denied.", status=403)
            return self._apply_common_vary(resp, preflight=True)

        req_method = request.headers.get("access-control-request-method", "").strip().upper()
        if (
            self.allowed_methods
            and "*" not in self.allowed_methods
            and req_method not in self.allowed_methods
        ):
            resp = text("CORS method denied.", status=403)
            return self._apply_common_vary(resp, preflight=True)

        resp = no_content()
        resp = resp.with_header("Access-Control-Allow-Origin", matched)
        if self.allowed_methods:
            allow_methods = "*" if "*" in self.allowed_methods else ", ".join(self.allowed_methods)
            resp = resp.with_header("Access-Control-Allow-Methods", allow_methods)
        if self.allowed_headers:
            if "*" in self.allowed_headers and not self.allow_credentials:
                resp = resp.with_header("Access-Control-Allow-Headers", "*")
            else:
                req_hdrs = request.headers.get("access-control-request-headers", "")
                allow_hdrs = (
                    req_hdrs
                    if "*" in self.allowed_headers and req_hdrs
                    else ", ".join(self.allowed_headers)
                )
                resp = resp.with_header("Access-Control-Allow-Headers", allow_hdrs)
        if self.allow_credentials:
            resp = resp.with_header("Access-Control-Allow-Credentials", "true")
        if self.max_age > 0:
            resp = resp.with_header("Access-Control-Max-Age", str(self.max_age))
        return self._apply_common_vary(resp, preflight=True)

    async def handle(self, request: Request, next: Next) -> Response:
        if not self._matches_path(request):
            return await next(request)

        origins = [
            value.decode("latin-1").strip()
            for name, value in request.headers.raw
            if name == b"origin"
        ]
        origin = origins[0] if len(origins) == 1 else ""
        if self._is_preflight(request):
            return self._handle_preflight(request, origin)

        resp = await next(request)
        resp = self._apply_common_vary(resp, preflight=False)
        if not origin:
            return resp

        matched = self._match_origin(origin)
        if matched is None:
            return resp

        resp = resp.with_header("Access-Control-Allow-Origin", matched)
        if self.allow_credentials:
            resp = resp.with_header("Access-Control-Allow-Credentials", "true")
        if self.exposed_headers:
            resp = resp.with_header(
                "Access-Control-Expose-Headers", ", ".join(self.exposed_headers)
            )
        return resp
