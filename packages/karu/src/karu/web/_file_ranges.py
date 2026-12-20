"""Byte-range parsing and conditional range header helpers for file delivery."""

from __future__ import annotations

from collections.abc import Mapping

from starlette.datastructures import Headers, MutableHeaders

from karu.web.response import Response

DEFAULT_FILE_CHUNK_SIZE = 64 * 1024
_MAX_RANGES = 100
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
]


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
