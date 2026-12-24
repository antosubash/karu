"""Browser "secure context" rules for the TestClient cookie jar (localhost counts as secure)."""

from __future__ import annotations

import ipaddress

import httpx2

__all__ = ["insecure_secure_cookie_name", "is_loopback_host"]


def is_loopback_host(host: str) -> bool:
    """True for hosts browsers treat as a secure context over plain http (``localhost``, loopback).

    ``localhost.local`` is how ``http.cookiejar`` spells a dot-less ``localhost`` internally.
    """
    bare = host.strip().lower().rstrip(".").strip("[]")
    if bare in ("localhost", "localhost.local") or bare.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(bare).is_loopback
    except ValueError:
        return False


def insecure_secure_cookie_name(raw_header: str, request_url: httpx2.URL) -> str | None:
    """Name of a ``Secure`` cookie set over plain http to a non-loopback host (never sent back)."""
    if request_url.scheme != "http" or is_loopback_host(request_url.host or ""):
        return None
    parts = raw_header.split(";")
    if not any(p.strip().lower() == "secure" for p in parts[1:]):
        return None
    return parts[0].partition("=")[0].strip() or None
