"""URL-scoped cookie selection, override merging, and expiry keys for TestClient."""

from __future__ import annotations

import email.message
import ipaddress
from collections.abc import Mapping
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar
from http.cookies import SimpleCookie
from typing import Any, cast
from urllib.parse import urlsplit

import httpx2
from starlette.requests import cookie_parser

from karu._internal.clock import ensure_utc
from karu.testing._secure_context import is_loopback_host

__all__ = [
    "ScopedCookieJar",
    "build_request_with_cookies",
    "clear_matching_expiries",
    "default_cookie_path",
    "normalize_cookie_key",
    "parse_cookie_expiry_updates",
    "prune_expired_cookie_jar",
]

type CookieKey = tuple[str, str, str, bool]


def default_cookie_path(url_path: str) -> str:
    """Compute RFC 6265 §5.1.4 default-path from a request URL path."""
    if not url_path or not url_path.startswith("/"):
        return "/"
    last_slash = url_path.rfind("/")
    return url_path[:last_slash] if last_slash > 0 else "/"


def normalize_cookie_key(
    name: str,
    domain: str = "",
    path: str = "/",
    *,
    host_only: bool = False,
) -> CookieKey:
    """Normalize cookie identity to (name, lowercased domain, path, host_only)."""
    norm_dom = domain.strip().lower().lstrip(".") if not host_only else domain.strip().lower()
    return (name, norm_dom, path.strip() or "/", host_only)


def _request_host_matches_domain(req_host: str, domain: str) -> bool:
    if not req_host or not domain:
        return False
    if req_host == domain:
        return True
    try:
        ipaddress.ip_address(req_host)
        return False
    except ValueError:
        return req_host.endswith(f".{domain}")


def _split_outside_quotes(raw: str, sep: str) -> list[str]:
    """Split ``raw`` on ``sep`` ignoring occurrences inside double-quoted strings."""
    parts: list[str] = []
    start = 0
    in_quotes = False
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if in_quotes and ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == sep and not in_quotes:
            parts.append(raw[start:idx])
            start = idx + 1
    parts.append(raw[start:])
    return parts


def _set_cookie_domains_allowed(raw_header: str, req_host: str) -> bool:
    """Reject a cookie string carrying any Domain attribute invalid for ``req_host``."""
    for part in _split_outside_quotes(raw_header, ";")[1:]:
        key, sep, val = part.partition("=")
        if not sep or key.strip().lower() != "domain":
            continue
        dom = val.strip().strip('"').strip().lower().lstrip(".")
        if dom and not _request_host_matches_domain(req_host, dom):
            return False
    return True


class _FilteredCookieResponse:
    def __init__(self, headers: email.message.Message) -> None:
        self._headers = headers

    def info(self) -> email.message.Message:
        return self._headers


class ScopedCookieJar(CookieJar):
    """CookieJar that drops cross-domain Set-Cookie headers before stdlib parsing.

    Python's ``http.cookiejar`` deletes cookies on ``Max-Age=0`` or past ``Expires``
    inside ``make_cookies()`` before ``CookiePolicy.set_ok()`` runs. ``Secure`` cookies are sent
    back to ``localhost``/loopback hosts over plain http (a browser "secure context"), so the
    production-default ``SESSION_SECURE_COOKIE=true`` works against ``http://localhost``.
    """

    def make_cookies(self, response: Any, request: Any) -> Any:
        cookies = super().make_cookies(response, request)
        if is_loopback_host(urlsplit(request.get_full_url()).hostname or ""):
            # httpx2 copies the jar into a default-policy CookieJar per request, so the
            # browser's "localhost is a secure context" rule is applied at storage time.
            for cookie in cookies:
                cookie.secure = False
        return cookies

    def extract_cookies(self, response: Any, request: Any) -> None:
        req_host = (urlsplit(request.get_full_url()).hostname or "").strip().lower()
        filtered = email.message.Message()
        for key, value in response.info().items():
            low_key = key.lower()
            if low_key == "set-cookie":
                if not _set_cookie_domains_allowed(value, req_host):
                    continue
            elif low_key == "set-cookie2":
                kept = [
                    item.strip()
                    for item in _split_outside_quotes(value, ",")
                    if item.strip() and _set_cookie_domains_allowed(item, req_host)
                ]
                if not kept:
                    continue
                value = ", ".join(kept)
            filtered[key] = value
        super().extract_cookies(cast(Any, _FilteredCookieResponse(filtered)), request)


_SIMPLE_COOKIE_UNSUPPORTED_FLAGS = frozenset({"partitioned"})


def _strip_unsupported_cookie_flags(raw_header: str) -> str:
    parts = _split_outside_quotes(raw_header, ";")
    if len(parts) <= 1:
        return raw_header
    kept = [parts[0]]
    for part in parts[1:]:
        if "=" not in part and part.strip().lower() in _SIMPLE_COOKIE_UNSUPPORTED_FLAGS:
            continue
        kept.append(part)
    return ";".join(kept)


def parse_cookie_expiry_updates(
    raw_header: str,
    now: datetime,
    request_url: httpx2.URL,
) -> list[tuple[CookieKey, datetime | None]]:
    """Parse Set-Cookie expiry updates; None clears prior expiry for session replacements."""
    updates: list[tuple[CookieKey, datetime | None]] = []
    req_host = (request_url.host or "").strip().lower()
    if not _set_cookie_domains_allowed(raw_header, req_host):
        return updates
    jar = SimpleCookie()
    jar.load(_strip_unsupported_cookie_flags(raw_header))
    def_path = default_cookie_path(request_url.path)
    for name, morsel in jar.items():
        raw_dom = morsel["domain"].strip().lower()
        host_only = not raw_dom
        eff_dom = req_host if host_only else raw_dom.lstrip(".")
        eff_path = morsel["path"].strip() or def_path
        key = normalize_cookie_key(name, eff_dom, eff_path, host_only=host_only)
        max_age = morsel["max-age"].strip()
        expires = morsel["expires"].strip()
        if max_age:
            try:
                updates.append((key, now + timedelta(seconds=int(max_age))))
                continue
            except ValueError:
                pass
        if expires:
            try:
                updates.append((key, ensure_utc(parsedate_to_datetime(expires))))
                continue
            except (TypeError, ValueError):
                pass
        updates.append((key, None))
    return updates


def _jar_domain_matches(cookie: Any, target_domain: str, *, host_only: bool) -> bool:
    c_dom = (cookie.domain or "").strip().lower()
    c_bare = c_dom.lstrip(".")
    c_host_only = not bool(getattr(cookie, "domain_specified", False))
    if not target_domain:
        return not c_dom
    if host_only:
        return c_host_only and (
            c_bare == target_domain
            or (target_domain == "localhost" and c_bare == "localhost.local")
        )
    return not c_host_only and c_bare == target_domain


def clear_matching_expiries(
    expiries: dict[CookieKey, datetime],
    name: str,
    domain: str,
    path: str,
) -> None:
    """Drop stale expiry records superseded by a manual set_cookie() call."""
    norm_dom = domain.strip().lower().lstrip(".")
    norm_path = path.strip() or "/"
    for key in list(expiries):
        exp_name, exp_dom, exp_path, exp_host_only = key
        if exp_name != name or exp_path != norm_path:
            continue
        if not norm_dom:
            if exp_dom == "":
                expiries.pop(key, None)
        elif not exp_host_only and exp_dom == norm_dom:
            expiries.pop(key, None)


def prune_expired_cookie_jar(
    expiries: dict[CookieKey, datetime],
    jar: Any,
    now: datetime,
) -> None:
    """Remove cookies whose tracked expiry timestamp has passed."""
    expired_keys = [k for k, exp in expiries.items() if exp <= now]
    for name, domain, path, host_only in expired_keys:
        expiries.pop((name, domain, path, host_only), None)
        for cookie in list(jar):
            c_path = cookie.path or "/"
            if (
                cookie.name == name
                and c_path == path
                and _jar_domain_matches(cookie, domain, host_only=host_only)
            ):
                jar.clear(cookie.domain, cookie.path, cookie.name)


def _split_cookie_pairs(raw_headers: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in raw_headers:
        for chunk in raw.split(";"):
            key, sep, val = chunk.partition("=")
            if sep and key.strip():
                pairs.append((key.strip(), val.strip()))
    return pairs


def build_request_with_cookies(
    client: httpx2.AsyncClient,
    method: str,
    url: str,
    req_cookies: Mapping[str, str],
    kwargs: dict[str, Any],
) -> httpx2.Request:
    """Select URL-scoped jar cookies via httpx2, then merge header and per-request overrides."""
    raw_headers = httpx2.Headers(kwargs.get("headers"))
    caller_cookie_headers = raw_headers.get_list("cookie")
    stripped_headers = httpx2.Headers(
        [(k, v) for k, v in raw_headers.raw if k.lower() != b"cookie"]
    )
    req_kwargs: dict[str, Any] = dict(kwargs)
    req_kwargs["headers"] = stripped_headers
    request = client.build_request(method, url, **req_kwargs)
    jar_pairs = _split_cookie_pairs(request.headers.get_list("cookie"))
    overrides = cookie_parser("; ".join(caller_cookie_headers))
    for key, val in req_cookies.items():
        overrides[str(key)] = str(val)
    merged: list[tuple[str, str]] = [(k, v) for k, v in jar_pairs if k not in overrides]
    merged.extend(overrides.items())
    if merged:
        request.headers["cookie"] = "; ".join(f"{k}={v}" for k, v in merged)
    else:
        request.headers.pop("cookie", None)
    return request
