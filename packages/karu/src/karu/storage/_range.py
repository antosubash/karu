"""Conditional (If-None-Match) and HTTP byte-range streaming helpers for storage routes."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Mapping

from starlette.datastructures import Headers
from starlette.responses import FileResponse

from karu.storage.contracts import Disk, Metadata
from karu.web._file_ranges import (
    DEFAULT_FILE_CHUNK_SIZE,
    build_range_error_headers,
    if_range_allows_range,
    parse_byte_ranges,
)
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.request import Request
from karu.web.response import Response, stream, text

__all__ = ["format_etag", "maybe_conditional_or_range"]


def format_etag(raw: str | None) -> str | None:
    """Format a raw disk ETag string as a quoted RFC 9110 entity-tag."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.startswith(('"', 'W/"')):
        return cleaned
    return f'"{cleaned}"'


def _validate_media_type(media_type: str) -> str:
    if "\r" in media_type or "\n" in media_type or "\x00" in media_type:
        raise ValueError("Invalid media_type header value.")
    media_type.encode("latin-1")
    return media_type


async def _iter_range(
    disk: Disk,
    norm: str,
    start: int,
    end: int,
    *,
    chunk_size: int = DEFAULT_FILE_CHUNK_SIZE,
) -> AsyncIterator[bytes]:
    pos = start
    while pos < end:
        chunk = await disk.get_range(norm, pos, min(pos + chunk_size, end))
        if not chunk:
            raise RuntimeError("File is shorter than expected.")
        pos += len(chunk)
        yield chunk


def _stream_single_range(
    disk: Disk,
    norm: str,
    size: int,
    media_type: str,
    base_headers: Mapping[str, str],
    start: int,
    end: int,
) -> Response:
    hdrs = dict(base_headers)
    hdrs["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
    hdrs["Content-Length"] = str(end - start)
    return stream(
        _iter_range(disk, norm, start, end), status=206, media_type=media_type, headers=hdrs
    )


def _stream_multipart_ranges(
    disk: Disk,
    norm: str,
    meta: Metadata,
    media_type: str,
    base_headers: Mapping[str, str],
    ranges: list[tuple[int, int]],
) -> Response:
    safe_ct = _validate_media_type(media_type)
    boundary = secrets.token_hex(12)
    helper = FileResponse(path=norm, media_type=safe_ct)
    total_len, hdr_gen = helper.generate_multipart(ranges, boundary, meta.size, safe_ct)
    closing = f"--{boundary}--".encode("latin-1")
    hdrs = dict(base_headers)
    hdrs["Content-Type"] = f"multipart/byteranges; boundary={boundary}"
    hdrs["Content-Length"] = str(total_len)

    async def _body() -> AsyncIterator[bytes]:
        for s, e in ranges:
            yield hdr_gen(s, e)
            async for chunk in _iter_range(disk, norm, s, e):
                yield chunk
            yield b"\r\n"
        yield closing

    return stream(_body(), status=206, media_type=hdrs["Content-Type"], headers=hdrs)


def maybe_conditional_or_range(
    disk: Disk,
    norm: str,
    meta: Metadata,
    media_type: str,
    base_headers: dict[str, str],
    request: Request,
) -> Response | None:
    """Return a 304, 412, 206, 400, or 416 response when request headers trigger it, else None."""
    hdr_view = Headers(headers=base_headers)
    etag_val = hdr_view.get("etag", "")
    inm_values = request.headers.getlist("if-none-match")
    if inm_values and if_none_match_hits(inm_values, etag_val):
        if request.method in ("GET", "HEAD"):
            return build_not_modified_response(hdr_view)
        return Response(status=412, headers=build_range_error_headers(hdr_view))

    if request.method != "GET":
        return None
    http_range = request.headers.get("range")
    if http_range is None:
        return None
    if_range = request.headers.get("if-range")
    if if_range is not None and not if_range_allows_range(if_range, hdr_view):
        return None

    ranges, err_status = parse_byte_ranges(http_range, meta.size)
    if err_status == 400:
        return text(
            "Malformed Range header",
            status=400,
            headers=build_range_error_headers(hdr_view),
        )
    if err_status == 416:
        return Response(
            status=416,
            headers=build_range_error_headers(hdr_view, {"Content-Range": f"bytes */{meta.size}"}),
        )
    if not ranges:
        return None
    if len(ranges) == 1:
        start, end = ranges[0]
        return _stream_single_range(disk, norm, meta.size, media_type, base_headers, start, end)
    return _stream_multipart_ranges(disk, norm, meta, media_type, base_headers, ranges)
