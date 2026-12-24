"""Byte-range parsing and conditional range header helpers for file delivery."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Mapping, Sequence

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse

from karu.web.response import Response

DEFAULT_FILE_CHUNK_SIZE = 64 * 1024
_MAX_RANGES = 100
_MAX_POSITION_DIGITS = 20  # any file size fits, and int() raises on very long input
_REPRESENTATION_HEADERS = frozenset(
    {
        "content-length",
        "content-type",
        "content-range",
        "content-encoding",
        "accept-ranges",
        "etag",
        "last-modified",
    }
)

__all__ = [
    "DEFAULT_FILE_CHUNK_SIZE",
    "build_range_error_headers",
    "if_range_allows_range",
    "parse_byte_ranges",
    "prepare_multipart_byteranges",
    "validate_media_type",
]


def validate_media_type(media_type: str) -> str:
    """Reject CR/LF/NUL and non-latin-1 characters in Content-Type values."""
    if "\r" in media_type or "\n" in media_type or "\x00" in media_type:
        raise ValueError("Invalid media_type header value.")
    media_type.encode("latin-1")
    return media_type


def prepare_multipart_byteranges(
    ranges: Sequence[tuple[int, int]],
    total_size: int,
    media_type: str,
    file_path: os.PathLike[str] | str,
) -> tuple[str, int, Callable[[int, int], bytes]]:
    """Build random boundary, Content-Length, and part-header generator for 206 multipart."""
    safe_ct = validate_media_type(media_type)
    boundary = secrets.token_hex(12)
    helper = FileResponse(path=file_path, media_type=safe_ct)
    content_length, hdr_gen = helper.generate_multipart(ranges, boundary, total_size, safe_ct)
    return boundary, content_length, hdr_gen


def build_range_error_headers(
    source: Response | Headers | MutableHeaders | Mapping[str, str],
    extra: Mapping[str, str] | None = None,
) -> MutableHeaders:
    hdrs = MutableHeaders()
    if isinstance(source, Response):
        raw_items = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in source.headers.raw]
    elif isinstance(source, (Headers, MutableHeaders)):
        raw_items = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in source.raw]
    else:
        raw_items = list(source.items())
    for k, v in raw_items:
        if k.lower() not in _REPRESENTATION_HEADERS:
            hdrs.append(k, v)
    if extra:
        for k, v in extra.items():
            hdrs[k] = v
    return hdrs


def if_range_allows_range(if_range: str, headers: Headers | MutableHeaders) -> bool:
    if if_range.startswith("W/"):
        return False
    return if_range == headers.get("etag") or if_range == headers.get("last-modified")


def parse_byte_ranges(http_range: str, file_size: int) -> tuple[list[tuple[int, int]] | None, int]:
    """Return (ranges, error_status): error_status is 0 when valid, else 400 or 416."""
    if "=" not in http_range:
        return None, 400
    units, spec = http_range.split("=", 1)
    if units.strip().lower() != "bytes":
        return None, 400
    if spec.count(",") + 1 > _MAX_RANGES:
        return [], 0
    raw_ranges: list[tuple[int, int]] = []
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part or part == "-" or "-" not in part:
            continue
        start_s, end_s = (s.strip() for s in part.split("-", 1))
        if (start_s and not (start_s.isascii() and start_s.isdigit())) or (
            end_s and not (end_s.isascii() and end_s.isdigit())
        ):
            return None, 400
        if max(len(start_s), len(end_s)) > _MAX_POSITION_DIGITS:
            return None, 400
        if start_s and end_s and int(end_s) < int(start_s):
            return None, 400
        start = int(start_s) if start_s else max(file_size - int(end_s), 0)
        end = int(end_s) + 1 if start_s and end_s and int(end_s) < file_size else file_size
        raw_ranges.append((start, end))
    if not raw_ranges:
        return None, 400
    ranges = [(s, e) for s, e in raw_ranges if 0 <= s < file_size]
    if not ranges:
        return None, 416
    if len(ranges) == 1:
        return ranges, 0
    ranges.sort()
    merged: list[tuple[int, int]] = [ranges[0]]
    for start, end in ranges[1:]:
        last_s, last_e = merged[-1]
        if start <= last_e:
            merged[-1] = (last_s, max(last_e, end))
        else:
            merged.append((start, end))
    return merged, 0
