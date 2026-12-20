"""Conditional (If-None-Match) and HTTP byte-range streaming helpers for storage routes."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Mapping

from starlette.datastructures import Headers, MutableHeaders

from karu.storage.contracts import Disk, Metadata
from karu.web._file_ranges import if_range_allows_range, parse_byte_ranges
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.request import Request
from karu.web.response import Response, stream, text

__all__ = ["format_etag", "maybe_conditional_or_range"]

_DEFAULT_CHUNK_SIZE = 65536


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


async def _iter_range(
    disk: Disk,
    norm: str,
    start: int,
    end: int,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
) -> AsyncIterator[bytes]:
    pos = start
    while pos < end:
        chunk = await disk.get_range(norm, pos, min(pos + chunk_size, end))
        if not chunk:
            break
        pos += len(chunk)
        yield chunk


def _range_error_headers(
    base_headers: Mapping[str, str],
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    skip = {"content-length", "content-type", "content-range", "accept-ranges", "etag"}
    out = {k: v for k, v in base_headers.items() if k.lower() not in skip}
    if extra:
        out.update(extra)
    return out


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
    boundary = hashlib.sha256(f"{norm}:{meta.size}:{meta.etag or ''}".encode()).hexdigest()[:16]
    part_headers = [
        (
            f"--{boundary}\r\n"
            f"Content-Type: {media_type}\r\n"
            f"Content-Range: bytes {s}-{e - 1}/{meta.size}\r\n\r\n"
        ).encode("latin-1")
        for s, e in ranges
    ]
    closing = f"--{boundary}--".encode("latin-1")
    total_len = sum(
        len(ph) + (e - s) + 2 for ph, (s, e) in zip(part_headers, ranges, strict=True)
    ) + len(closing)
    hdrs = dict(base_headers)
    hdrs["Content-Type"] = f"multipart/byteranges; boundary={boundary}"
    hdrs["Content-Length"] = str(total_len)

    async def _body() -> AsyncIterator[bytes]:
        for ph, (s, e) in zip(part_headers, ranges, strict=True):
            yield ph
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
    """Return a 304, 206, 400, or 416 response when request headers trigger it, else None."""
    etag_val = base_headers.get("ETag", "")
    if etag_val and if_none_match_hits(request.headers.getlist("if-none-match"), etag_val):
        return build_not_modified_response(Headers(headers=base_headers))

    if request.method != "GET":
        return None
    http_range = request.headers.get("range")
    if http_range is None:
        return None
    if_range = request.headers.get("if-range")
    if if_range is not None and not if_range_allows_range(
        if_range, MutableHeaders(headers=base_headers)
    ):
        return None

    ranges, err_status = parse_byte_ranges(http_range, meta.size)
    if err_status == 400:
        return text(
            "Malformed Range header",
            status=400,
            headers=_range_error_headers(base_headers),
        )
    if err_status == 416:
        return Response(
            status=416,
            headers=MutableHeaders(
                headers=_range_error_headers(
                    base_headers, {"Content-Range": f"bytes */{meta.size}"}
                )
            ),
        )
    if not ranges:
        return None
    if len(ranges) == 1:
        start, end = ranges[0]
        return _stream_single_range(disk, norm, meta.size, media_type, base_headers, start, end)
    return _stream_multipart_ranges(disk, norm, meta, media_type, base_headers, ranges)
