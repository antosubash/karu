"""Default security response headers and Host header allowlist middleware."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from karu._internal.errors import BadRequestError
from karu._internal.hostpattern import is_subdomain, match_host
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["SecurityHeaders", "TrustHosts"]


class SecurityHeaders:
    """Set conservative security headers without overriding values already set on responses."""

    def __init__(
        self,
        *,
        frame_options: str = "SAMEORIGIN",
        content_type_options: str = "nosniff",
        content_security_policy: str | None = None,
        referrer_policy: str | None = "strict-origin-when-cross-origin",
        permissions_policy: str | None = None,
        hsts: str | None = None,
    ) -> None:
        self._frame_options = frame_options
        self._content_type_options = content_type_options
        self._content_security_policy = content_security_policy
        self._referrer_policy = referrer_policy
        self._permissions_policy = permissions_policy
        self._hsts = hsts

    async def handle(self, request: Request, next: Next) -> Response:
        resp = await next(request)
        if self._frame_options and "x-frame-options" not in resp.headers:
            resp = resp.with_header("X-Frame-Options", self._frame_options)
        if self._content_type_options and "x-content-type-options" not in resp.headers:
            resp = resp.with_header("X-Content-Type-Options", self._content_type_options)
        if self._content_security_policy and "content-security-policy" not in resp.headers:
            resp = resp.with_header("Content-Security-Policy", self._content_security_policy)
        if self._referrer_policy and "referrer-policy" not in resp.headers:
            resp = resp.with_header("Referrer-Policy", self._referrer_policy)
        if self._permissions_policy and "permissions-policy" not in resp.headers:
            resp = resp.with_header("Permissions-Policy", self._permissions_policy)
        if self._hsts and request.is_secure and "strict-transport-security" not in resp.headers:
            resp = resp.with_header("Strict-Transport-Security", self._hsts)
        return resp


def _extract_app_host(app_url: str) -> str:
    if not app_url.strip():
        return ""
    parsed = urlsplit(app_url.strip())
    return (parsed.hostname or "").lower().rstrip(".")


def _strip_brackets(host: str) -> str:
    cleaned = host.strip().lower().rstrip(".")
    if cleaned.startswith("[") and cleaned.endswith("]"):
        return cleaned[1:-1]
    return cleaned


class TrustHosts:
    """Reject requests whose Host header is not allowlisted (skipped in local and testing)."""

    def __init__(
        self,
        hosts: Sequence[str] = (),
        *,
        app_url: str = "",
        env: str = "production",
        subdomains: bool = True,
    ) -> None:
        self._explicit_hosts: tuple[str, ...] = tuple(h.strip().lower() for h in hosts if h.strip())
        self._app_host = _extract_app_host(app_url)
        self._env = env.strip().lower()
        self._subdomains = subdomains

    def _is_trusted(self, hostname: str) -> bool:
        candidate = _strip_brackets(hostname)
        if not candidate:
            return False
        if self._explicit_hosts:
            for pattern in self._explicit_hosts:
                if match_host(pattern, candidate):
                    return True
                if (
                    self._subdomains
                    and not pattern.startswith("*.")
                    and pattern != "*"
                    and is_subdomain(candidate, pattern)
                ):
                    return True
            return False
        if not self._app_host:
            return True
        if candidate == self._app_host:
            return True
        return self._subdomains and is_subdomain(candidate, self._app_host)

    def allows_host(self, hostname: str) -> bool:
        """Return True when hostname is trusted (or env is local/testing)."""
        if self._env in ("local", "testing"):
            return True
        return self._is_trusted(hostname)

    async def handle(self, request: Request, next: Next) -> Response:
        if not self.allows_host(request.hostname):
            request.set_reason("untrusted-host")
            raise BadRequestError("Untrusted host header.")
        return await next(request)
