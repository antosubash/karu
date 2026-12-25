"""Default security response headers and Host header allowlist middleware."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from karu._internal.errors import BadRequestError
from karu._internal.hostpattern import is_subdomain, match_host
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response, is_html

__all__ = ["SecurityHeaders", "TrustHosts"]


_DEFAULT_CSP = "base-uri 'self'; object-src 'none'"
_DEFAULT_PERMISSIONS = "camera=(), geolocation=(), microphone=()"


class SecurityHeaders:
    """Set conservative security headers without overriding values already set on responses.

    ``None`` leaves a header out. The default policies for content and permissions go on HTML
    pages, and your own on every response. ``hsts``, such as ``"max-age=31536000"``, is only sent
    over https. It is off by default, because browsers remember it, and because the proxy that
    ends https often sends its own.
    """

    def __init__(
        self,
        *,
        frame_options: str | None = "SAMEORIGIN",
        content_type_options: str | None = "nosniff",
        content_security_policy: str | None = _DEFAULT_CSP,
        referrer_policy: str | None = "strict-origin-when-cross-origin",
        permissions_policy: str | None = _DEFAULT_PERMISSIONS,
        hsts: str | None = None,
    ) -> None:
        self._headers = {
            "X-Frame-Options": frame_options,
            "X-Content-Type-Options": content_type_options,
            "Content-Security-Policy": content_security_policy,
            "Referrer-Policy": referrer_policy,
            "Permissions-Policy": permissions_policy,
            "Strict-Transport-Security": hsts,
        }

    async def handle(self, request: Request, next: Next) -> Response:
        resp = await next(request)
        headers = resp.headers.mutablecopy()
        for name, value in self._headers.items():
            if value and name not in headers and _applies(value, name, request, resp):
                headers[name] = value
        return resp._clone(headers=headers)  # one copy instead of one for each header


def _applies(value: str, name: str, request: Request, resp: Response) -> bool:
    if value in (_DEFAULT_CSP, _DEFAULT_PERMISSIONS):
        return is_html(resp)
    return name != "Strict-Transport-Security" or request.is_secure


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
