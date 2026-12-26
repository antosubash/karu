"""Default security response headers and Host header allowlist middleware."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders

from karu._internal.errors import BadRequestError
from karu._internal.hostpattern import is_subdomain, match_host
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response, is_html

__all__ = ["SecurityHeaders", "TrustHosts"]


_DEFAULT_CSP = "base-uri 'self'; object-src 'none'"
_HSTS = b"strict-transport-security"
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
        headers = {
            "x-frame-options": frame_options,
            "x-content-type-options": content_type_options,
            "content-security-policy": content_security_policy,
            "referrer-policy": referrer_policy,
            "permissions-policy": permissions_policy,
            "strict-transport-security": hsts,
        }
        encoded = [
            (name.encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
            if value
        ]
        page_only = (_DEFAULT_CSP.encode(), _DEFAULT_PERMISSIONS.encode())
        on_pages = [header for header in encoded if header[1] in page_only]
        always = [header for header in encoded if header[1] not in page_only]
        self._always_https = tuple(always)
        self._always_http = tuple(h for h in always if h[0] != _HSTS)
        self._pages_https = (*always, *on_pages)
        self._pages_http = tuple(h for h in self._pages_https if h[0] != _HSTS)

    async def handle(self, request: Request, next: Next) -> Response:
        resp = await next(request)
        if is_html(resp):
            wanted = self._pages_https if request.is_secure else self._pages_http
        else:
            wanted = self._always_https if request.is_secure else self._always_http
        if not wanted:
            return resp
        raw = resp.headers.raw
        if not raw:
            return resp._clone(headers=MutableHeaders(raw=list(wanted)))
        present = {name for name, _ in raw}
        added = [(name, value) for name, value in wanted if name not in present]
        if not added:
            return resp
        return resp._clone(headers=MutableHeaders(raw=[*raw, *added]))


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
