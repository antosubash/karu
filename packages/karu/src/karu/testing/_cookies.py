"""URL-scoped cookie selection, override merging, and expiry keys for TestClient."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from typing import Any

import httpx

from karu._internal.clock import ensure_utc
from karu.web.input import parse_cookies

__all__ = [
    "build_request_with_cookies",
    "clear_matching_expiries",
    "normalize_cookie_key",
    "parse_cookie_expiry",
]


def parse_cookie_expiry(
    raw_header: str, now: datetime
) -> list[tuple[tuple[str, str, str], datetime]]:
    """Extract normalized (name, domain, path) -> expiry timestamps from a Set-Cookie header."""
    parsed: list[tuple[tuple[str, str, str], datetime]] = []
    jar = SimpleCookie()
    jar.load(raw_header)
    for name, morsel in jar.items():
        key = normalize_cookie_key(name, morsel["domain"], morsel["path"])
        max_age = morsel["max-age"].strip()
        expires = morsel["expires"].strip()
        if max_age:
            try:
                parsed.append((key, now + timedelta(seconds=int(max_age))))
                continue
            except ValueError:
                pass
        if expires:
            try:
                parsed.append((key, ensure_utc(parsedate_to_datetime(expires))))
            except (TypeError, ValueError):
                continue
    return parsed


def normalize_cookie_key(name: str, domain: str = "", path: str = "/") -> tuple[str, str, str]:
    """Normalize cookie identity to (name, lowercased domain, path defaulting to '/')."""
    return (name, domain.strip().lower(), path.strip() or "/")


def clear_matching_expiries(
    expiries: dict[tuple[str, str, str], datetime],
    name: str,
    domain: str,
    path: str,
) -> None:
    """Drop stale expiry records superseded by a manual set_cookie() call."""
    _, norm_dom, norm_path = normalize_cookie_key(name, domain, path)
    for key in list(expiries):
        exp_name, exp_dom, exp_path = key
        if exp_name != name or exp_path != norm_path:
            continue
        if (
            not norm_dom
            or not exp_dom
            or exp_dom == norm_dom
            or norm_dom.endswith(f".{exp_dom}")
            or exp_dom.endswith(f".{norm_dom}")
        ):
            expiries.pop(key, None)


def _split_cookie_pairs(raw_headers: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in raw_headers:
        for chunk in raw.split(";"):
            key, sep, val = chunk.partition("=")
            if sep and key.strip():
                pairs.append((key.strip(), val.strip()))
    return pairs


def build_request_with_cookies(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    req_cookies: Mapping[str, str],
    kwargs: dict[str, Any],
) -> httpx.Request:
    """Select URL-scoped jar cookies via HTTPX, then merge header and per-request overrides."""
    raw_headers = httpx.Headers(kwargs.get("headers"))
    caller_cookie_headers = raw_headers.get_list("cookie")
    stripped_headers = httpx.Headers([(k, v) for k, v in raw_headers.raw if k.lower() != b"cookie"])
    req_kwargs: dict[str, Any] = dict(kwargs)
    req_kwargs["headers"] = stripped_headers
    request = client.build_request(method, url, **req_kwargs)
    jar_pairs = _split_cookie_pairs(request.headers.get_list("cookie"))
    overrides = parse_cookies(caller_cookie_headers) if caller_cookie_headers else {}
    for key, val in req_cookies.items():
        overrides[str(key)] = str(val)
    merged: list[tuple[str, str]] = [(k, v) for k, v in jar_pairs if k not in overrides]
    merged.extend(overrides.items())
    if merged:
        request.headers["cookie"] = "; ".join(f"{k}={v}" for k, v in merged)
    else:
        request.headers.pop("cookie", None)
    return request
