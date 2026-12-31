"""Immutable HTTP cookies with CR/LF protection and AAD-bound AES-256-GCM encryption."""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from http.cookies import SimpleCookie
from typing import Literal

from karu._internal.clock import ensure_utc
from karu._internal.protocols import EncrypterProtocol

type SameSite = Literal["lax", "strict", "none"]

FOREVER_MAX_AGE = 400 * 86400
_VALID_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# Exact character set http.cookies.SimpleCookie leaves unquoted (_LegalChars).
_UNQUOTED_VALUE_RE = re.compile(r"^[!#$%&'*+\-.^_`|~:0-9A-Za-z]+\Z")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_VALID_SAMESITE = frozenset({"lax", "strict", "none"})
_SAMESITE_CANONICAL = {"lax": "Lax", "strict": "Strict", "none": "None"}

__all__ = [
    "FOREVER_MAX_AGE",
    "Cookie",
    "SameSite",
    "decrypt",
    "encrypt",
    "forever",
    "forget",
    "new",
    "session",
]


def _reject_control(value: str, field_name: str) -> None:
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"Cookie {field_name} must not contain CR, LF, or NUL characters.")


def _cookie_aad(name: str) -> bytes:
    return b"karu:cookie:" + name.encode("utf-8")


@dataclass(frozen=True, slots=True)
class Cookie:
    """Immutable HTTP Set-Cookie definition."""

    name: str
    value: str
    max_age: int | None = None
    expires: datetime | None = None
    path: str = "/"
    domain: str | None = None
    secure: bool = True
    httponly: bool = True
    samesite: SameSite = "lax"

    def __post_init__(self) -> None:
        _reject_control(self.name, "name")
        if not self.name or not _VALID_NAME_RE.match(self.name):
            raise ValueError(f"Invalid cookie name: {self.name!r}")
        _reject_control(self.value, "value")
        _reject_control(self.path, "path")
        if ";" in self.path:
            raise ValueError("Cookie path must not contain ';'.")
        if self.domain is not None:
            _reject_control(self.domain, "domain")
            if ";" in self.domain:
                raise ValueError("Cookie domain must not contain ';'.")
        if self.samesite.lower() not in _VALID_SAMESITE:
            raise ValueError(f"Invalid SameSite value: {self.samesite!r}")
        if self.samesite.lower() == "none" and not self.secure:
            raise ValueError("Cookie with samesite='none' requires secure=True.")

    def _to_header_value_quoted(self) -> str:
        if (self.path and _CONTROL_RE.search(self.path) is not None) or (
            self.domain and _CONTROL_RE.search(self.domain) is not None
        ):
            raise ValueError("Cookie header must not contain control characters.")
        jar = SimpleCookie()
        jar[self.name] = self.value
        morsel = jar[self.name]
        if self.path:
            morsel["path"] = self.path
        if self.domain:
            morsel["domain"] = self.domain
        if self.max_age is not None:
            morsel["max-age"] = str(self.max_age)
        if self.expires is not None:
            morsel["expires"] = format_datetime(ensure_utc(self.expires), usegmt=True)
        if self.secure:
            morsel["secure"] = True
        if self.httponly:
            morsel["httponly"] = True
        morsel["samesite"] = _SAMESITE_CANONICAL[self.samesite.lower()]
        rendered = morsel.OutputString()
        _reject_control(rendered, "header")
        return rendered

    def to_header_value(self) -> str:
        """Format this cookie as a safe Set-Cookie header value."""
        if _UNQUOTED_VALUE_RE.match(self.value) is None:
            return self._to_header_value_quoted()
        parts = [f"{self.name}={self.value}"]
        if self.domain:
            parts.append(f"Domain={self.domain}")
        if self.expires is not None:
            parts.append(f"expires={format_datetime(ensure_utc(self.expires), usegmt=True)}")
        if self.httponly:
            parts.append("HttpOnly")
        if self.max_age is not None:
            parts.append(f"Max-Age={self.max_age}")
        if self.path:
            parts.append(f"Path={self.path}")
        parts.append(f"SameSite={_SAMESITE_CANONICAL[self.samesite.lower()]}")
        if self.secure:
            parts.append("Secure")
        rendered = "; ".join(parts)
        if _CONTROL_RE.search(rendered) is not None:
            raise ValueError("Cookie header must not contain control characters.")
        return rendered


def new(
    name: str,
    value: str,
    *,
    max_age: int | None = None,
    expires: datetime | None = None,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = True,
    samesite: SameSite = "lax",
) -> Cookie:
    """Create a cookie with explicit attributes."""
    return Cookie(
        name=name,
        value=value,
        max_age=max_age,
        expires=expires,
        path=path,
        domain=domain,
        secure=secure,
        httponly=httponly,
        samesite=samesite,
    )


def session(
    name: str,
    value: str,
    *,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = True,
    samesite: SameSite = "lax",
) -> Cookie:
    """Create a browser-session cookie (no Max-Age or Expires)."""
    return new(
        name,
        value,
        path=path,
        domain=domain,
        secure=secure,
        httponly=httponly,
        samesite=samesite,
    )


def forever(
    name: str,
    value: str,
    *,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = True,
    samesite: SameSite = "lax",
) -> Cookie:
    """Create a persistent cookie capped at the 400-day browser maximum."""
    return new(
        name,
        value,
        max_age=FOREVER_MAX_AGE,
        path=path,
        domain=domain,
        secure=secure,
        httponly=httponly,
        samesite=samesite,
    )


def forget(
    name: str,
    *,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = True,
    samesite: SameSite = "lax",
) -> Cookie:
    """Create an expired empty cookie that instructs clients to delete it."""
    return new(
        name,
        "",
        max_age=0,
        expires=datetime(1970, 1, 1, tzinfo=UTC),
        path=path,
        domain=domain,
        secure=secure,
        httponly=httponly,
        samesite=samesite,
    )


def encrypt(cookie: Cookie, encrypter: EncrypterProtocol) -> Cookie:
    """Encrypt cookie.value bound to cookie.name as AAD under the 'cookie' domain."""
    sealed = encrypter.encrypt_bytes(
        cookie.value.encode("utf-8"),
        domain="cookie",
        aad=_cookie_aad(cookie.name),
    )
    return dataclasses.replace(cookie, value=sealed)


def decrypt(name: str, raw: str, encrypter: EncrypterProtocol) -> str:
    """Decrypt a raw cookie value verifying its cookie-name AAD under the 'cookie' domain."""
    plaintext = encrypter.decrypt_bytes(
        raw,
        domain="cookie",
        aad=_cookie_aad(name),
    )
    return plaintext.decode("utf-8")
