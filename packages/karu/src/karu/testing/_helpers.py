"""Fake upload helpers (magic-byte images/files) and Precognition test client proxy."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Never
from urllib.parse import urlsplit

import httpx2

from karu._internal.hostpattern import parse_origin
from karu.web.redirect import encode_location

if TYPE_CHECKING:
    from karu.testing.client import TestClient
    from karu.testing.web import TestResponse

__all__ = [
    "JSON_UNSET",
    "PrecognitionClient",
    "build_post_json_kwargs",
    "fake_file",
    "fake_image",
    "redirect_location_matches",
]

JSON_UNSET: Any = object()
_BODY_KEYS = ("json", "content", "data")


def build_post_json_kwargs(
    data: Any, kwargs: dict[str, Any], *, default_empty_object: bool = True
) -> dict[str, Any]:
    """Normalize positional ``data`` or ``json=`` kwargs for ``TestClient.*_json``."""
    out = dict(kwargs)
    if data is not JSON_UNSET:
        if any(k in out for k in _BODY_KEYS):
            raise TypeError(
                "Pass either positional data or json=/content=/data= keyword argument, not both."
            )
        if data is None:
            raw_headers = out.get("headers")
            hdrs = httpx2.Headers(raw_headers) if raw_headers is not None else httpx2.Headers()
            if "content-type" not in hdrs:
                hdrs["Content-Type"] = "application/json"
            out["content"] = b"null"
            out["headers"] = hdrs
        else:
            out["json"] = data
        return out
    if default_empty_object and not any(k in out for k in _BODY_KEYS):
        out["json"] = {}
    return out


def redirect_location_matches(
    expected: str, actual: str | None, request_url: httpx2.URL | None
) -> bool:
    """Match exact Location or same-origin absolute URL (preserving path, query, and fragment)."""
    accepted = (expected, encode_location(expected))
    if actual in accepted:
        return True
    if not actual or request_url is None or not expected.startswith("/"):
        return False
    try:
        parts = urlsplit(actual)
    except ValueError:
        return False
    req_netloc = request_url.netloc.decode("ascii")
    target_origin = parse_origin(actual)
    req_origin = parse_origin(f"{request_url.scheme}://{req_netloc}")
    if target_origin is None or target_origin != req_origin:
        return False
    actual_rel = parts.path
    if parts.query:
        actual_rel = f"{actual_rel}?{parts.query}"
    if parts.fragment:
        actual_rel = f"{actual_rel}#{parts.fragment}"
    return actual_rel in accepted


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


def refuse_positional_body(method: str, body: tuple[object, ...]) -> None:
    """Name the two ways to send a body when one was passed by position."""
    if body:
        raise TypeError(
            f"{method}() takes the body by keyword: data=... for a form, json=... for JSON, "
            f"or call {method}_json(url, data)."
        )


def fake_file(
    name: str,
    content: bytes | str = b"fake-file-content",
    *,
    content_type: str = "application/octet-stream",
) -> tuple[str, bytes, str]:
    """Return an httpx2 multipart tuple (filename, bytes, content_type)."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    return (name, data, content_type)


def fake_image(name: str = "photo.png", *, fmt: str | None = None) -> tuple[str, bytes, str]:
    """Return an httpx2 multipart tuple with real magic bytes for PNG, JPEG, GIF, or WebP."""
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

    async def post(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("post", body)
        return await self.request("POST", url, **kwargs)

    async def post_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """POST JSON with Precognition headers (same ``data``/``json=`` rules as TestClient)."""
        return await self.post(url, **build_post_json_kwargs(data, kwargs))

    async def put(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("put", body)
        return await self.request("PUT", url, **kwargs)

    async def put_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """PUT JSON with Precognition headers (same ``data``/``json=`` rules as TestClient)."""
        return await self.put(url, **build_post_json_kwargs(data, kwargs))

    async def patch(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("patch", body)
        return await self.request("PATCH", url, **kwargs)

    async def patch_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """PATCH JSON with Precognition headers (same ``data``/``json=`` rules as TestClient)."""
        return await self.patch(url, **build_post_json_kwargs(data, kwargs))

    async def delete(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("delete", body)
        return await self.request("DELETE", url, **kwargs)

    async def delete_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """DELETE JSON with Precognition headers."""
        return await self.delete(
            url, **build_post_json_kwargs(data, kwargs, default_empty_object=False)
        )
