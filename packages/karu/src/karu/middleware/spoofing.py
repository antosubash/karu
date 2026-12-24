"""HTTP method spoofing middleware (strictly POST -> PUT/PATCH/DELETE via lossless peek)."""

from __future__ import annotations

import re
from urllib.parse import parse_qs

from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

ALLOWED_SPOOF_METHODS: frozenset[str] = frozenset({"PUT", "PATCH", "DELETE"})
PEEK_LIMIT = 65536

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_FIELD_NAME_RE = re.compile(rb'name="([^"]+)"|name=([^\s;]+)', re.IGNORECASE)

__all__ = ["ALLOWED_SPOOF_METHODS", "PEEK_LIMIT", "SpoofMethods"]


def _extract_boundary(content_type: str) -> bytes | None:
    match = _BOUNDARY_RE.search(content_type)
    if match is None:
        return None
    raw = match.group(1) or match.group(2)
    return raw.encode("latin-1") if raw else None


def _peek_urlencoded_method(body: bytes) -> str:
    if not body:
        return ""
    parsed = parse_qs(body.decode("latin-1"), keep_blank_values=False)
    values = parsed.get("_method")
    return values[0].strip() if values else ""


def _peek_multipart_method(body: bytes, boundary: bytes) -> str:
    delimiter = b"--" + boundary
    for part in body.split(delimiter)[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        sep = b"\r\n\r\n"
        idx = part.find(sep)
        if idx == -1:
            sep = b"\n\n"
            idx = part.find(sep)
            if idx == -1:
                continue
        header_block = part[:idx]
        value_block = part[idx + len(sep) :]
        name_match = _FIELD_NAME_RE.search(header_block)
        if name_match is None:
            continue
        field_name = name_match.group(1) or name_match.group(2)
        if field_name != b"_method":
            continue
        if value_block.endswith(b"\r\n"):
            value_block = value_block[:-2]
        elif value_block.endswith(b"\n"):
            value_block = value_block[:-1]
        return value_block.decode("utf-8", errors="ignore").strip()
    return ""


async def _extract_method_override(request: Request) -> str:
    header_val = request.headers.get("x-http-method-override", "").strip()
    if header_val:
        return header_val

    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type == "application/x-www-form-urlencoded":
        peeked = await request.peek_body(PEEK_LIMIT)
        found = _peek_urlencoded_method(peeked)
        if found:
            return found
    elif media_type == "multipart/form-data":
        boundary = _extract_boundary(content_type)
        if boundary is not None:
            peeked = await request.peek_body(PEEK_LIMIT)
            found = _peek_multipart_method(peeked, boundary)
            if found:
                return found

    return request.query_params.get("_method", "").strip()


class SpoofMethods:
    """Allow HTML forms and legacy clients to tunnel PUT/PATCH/DELETE over POST."""

    async def handle(self, request: Request, next: Next) -> Response:
        if request.method == "POST":
            candidate = (await _extract_method_override(request)).upper()
            if candidate in ALLOWED_SPOOF_METHODS:
                request.set_method(candidate)
        return await next(request)
