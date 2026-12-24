"""Host validation, subdomain checks, and wildcard matching helpers."""

from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from urllib.parse import urlsplit


def parse_digits(value: str) -> int | None:
    """Read an unsigned number from a request; ``None`` when it is not one.

    ``int()`` alone raises for other digits that ``isdigit()`` accepts and for very long text.
    """
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 20 else None


def parse_port(value: str) -> int | None:
    """Parse a TCP port, or None unless it is a number between 1 and 65535."""
    port = parse_digits(value)
    return port if port is not None and 1 <= port <= 65535 else None


def is_valid_host(value: str) -> bool:
    """Validate an HTTP Host header value (rejects userinfo, slashes, control chars)."""
    if not value:
        return False
    host = value
    port = ""
    if value.startswith("["):
        close = value.find("]")
        if close == -1:
            return False
        addr = value[1:close]
        try:
            ipaddress.IPv6Address(addr)
        except ValueError:
            return False
        port = value[close + 1 :]
        host = ""
    elif ":" in value:
        host, sep, rest = value.rpartition(":")
        if not host or not sep:
            return False
        port = ":" + rest

    if port and (not port.startswith(":") or parse_port(port[1:]) is None):
        return False

    if host:
        for ch in host:
            if not (ch.isascii() and (ch.isalnum() or ch in "-._")):
                return False
    return True


def parse_origin(url: str) -> tuple[str, str, int] | None:
    """Return (scheme, host, port) of an http(s) URL with the default port filled in, or None."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").rstrip(".")
    if parts.scheme not in ("http", "https") or not host or "\\" in parts.netloc:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


def is_subdomain(host: str, domain: str) -> bool:
    """Return True if host is a strict subdomain of domain."""
    h = host.lower().rstrip(".")
    d = domain.lower().rstrip(".")
    if not h or not d or h == d:
        return False
    return h.endswith("." + d)


def match_host(pattern: str, host: str) -> bool:
    """Match host against an exact domain, '*.example.com', or '*'."""
    p = pattern.strip().lower().rstrip(".")
    h = host.strip().lower().rstrip(".")
    if not p or not h:
        return False
    if p == "*":
        return True
    if p.startswith("*."):
        suffix = p[2:]
        return is_subdomain(h, suffix)
    return h == p


@lru_cache(maxsize=512)
def _compile_wildcard(pattern: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in pattern.split("*")]
    return re.compile("^" + ".*".join(parts) + "$", re.DOTALL)


def matches_wildcard(value: str, pattern: str) -> bool:
    """Return True when value matches pattern where '*' matches any sequence."""
    if pattern == "*":
        return True
    if "*" not in pattern:
        return value == pattern
    return _compile_wildcard(pattern).match(value) is not None
