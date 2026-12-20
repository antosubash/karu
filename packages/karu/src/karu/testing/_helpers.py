"""Fake upload helpers (magic-byte images/files) and Precognition test client proxy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from karu.testing.client import TestClient
    from karu.testing.web import TestResponse

__all__ = [
    "PrecognitionClient",
    "fake_file",
    "fake_image",
    "merge_cookie_header",
    "redirect_location_matches",
]


def merge_cookie_header(
    jar_cookies: Mapping[str, str],
    headers_in: Any,
    req_cookies: Mapping[str, str],
) -> httpx.Headers:
    """Merge jar cookies, existing Cookie header, and per-request cookies without mutating jar."""
    headers = httpx.Headers(headers_in)
    merged: dict[str, str] = dict(jar_cookies)
    raw_cookie = headers.get("cookie", "")
    if raw_cookie:
        for part in raw_cookie.split(";"):
            key, sep, val = part.partition("=")
            if sep and key.strip():
                merged[key.strip()] = val.strip()
    for key, val in req_cookies.items():
        merged[str(key)] = str(val)
    if merged:
        headers["cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items())
    return headers


def redirect_location_matches(expected: str, actual: str | None, request_url: httpx.URL) -> bool:
    """Match exact Location or same-origin absolute URL for relative expected paths."""
    if actual == expected:
        return True
    if not actual or not expected.startswith("/"):
        return False
    parts = urlsplit(actual)
    req_netloc = request_url.netloc.decode("ascii").lower()
    if parts.scheme.lower() != request_url.scheme.lower() or parts.netloc.lower() != req_netloc:
        return False
    actual_path = f"{parts.path}?{parts.query}" if parts.query else parts.path
    return actual_path == expected


# Minimal valid magic-byte payloads matching karu.validation.sniff_mime.
_FAKE_IMAGES: dict[str, tuple[bytes, str]] = {
    "png": (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00"
        b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82",
        "image/png",
    ),
    "jpg": (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9",
        "image/jpeg",
    ),
    "jpeg": (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9",
        "image/jpeg",
    ),
    "gif": (
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
        b"\x00\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;",
        "image/gif",
    ),
    "webp": (
        b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x000\x01\x00\x9d\x01*\x01\x00\x01\x00\x02\x004%",
        "image/webp",
    ),
}


def fake_file(
    name: str,
    content: bytes | str = b"fake-file-content",
    *,
    content_type: str = "application/octet-stream",
) -> tuple[str, bytes, str]:
    """Return an httpx multipart tuple (filename, bytes, content_type)."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    return (name, data, content_type)


def fake_image(name: str = "photo.png", *, fmt: str | None = None) -> tuple[str, bytes, str]:
    """Return an httpx multipart tuple with real magic bytes for PNG, JPEG, GIF, or WebP."""
    ext = (fmt or name.rsplit(".", 1)[-1]).lower().lstrip(".")
    if ext not in _FAKE_IMAGES:
        raise ValueError(f"Unsupported fake_image format: {ext!r}. Use png, jpeg, gif, or webp.")
    payload, mime = _FAKE_IMAGES[ext]
    return (name, payload, mime)


class PrecognitionClient:
    """Thin request proxy adding Precognition headers without mutating TestClient."""

    def __init__(self, client: TestClient, validate_only: str | Sequence[str] | None) -> None:
        self._client = client
        self._validate_only = (
            validate_only
            if isinstance(validate_only, str) or validate_only is None
            else ",".join(validate_only)
        )

    def _merge_headers(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        headers = dict(kwargs.get("headers") or {})
        headers["Precognition"] = "true"
        if self._validate_only:
            headers["Precognition-Validate-Only"] = self._validate_only
        return {**kwargs, "headers": headers}

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        return await self._client.request(method, url, **self._merge_headers(kwargs))

    async def post(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("DELETE", url, **kwargs)
