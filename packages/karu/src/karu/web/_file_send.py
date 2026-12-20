"""Single-open conditional and range-aware file delivery for send_file()."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import stat
from collections.abc import Awaitable, Callable, Sequence
from email.utils import formatdate
from mimetypes import guess_type
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse

from karu.cookie import Cookie
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.response import Response

type _ASGISend = Callable[[dict[str, Any]], Awaitable[None]]
_CHUNK_SIZE = 64 * 1024

__all__ = ["open_regular_file", "send_opened_file"]


def open_regular_file(path: os.PathLike[str] | str) -> tuple[BinaryIO, os.stat_result] | None:
    """Open path once and return (handle, fstat) if it is a regular file, else None."""
    try:
        fh = Path(path).open("rb")  # noqa: SIM115
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fh.fileno())
    except BaseException:
        fh.close()
        raise
    if not stat.S_ISREG(st.st_mode):
        fh.close()
        return None
    return fh, st


def _build_effective_headers(
    resp: Response,
    file_path: os.PathLike[str] | str,
    st: os.stat_result,
) -> MutableHeaders:
    merged = resp.headers.mutablecopy()
    media_type = resp.media_type or guess_type(resp.filename or str(file_path))[0]
    merged.setdefault("content-type", media_type or "application/octet-stream")
    merged.setdefault("accept-ranges", "bytes")
    if resp.filename is not None:
        encoded = quote(resp.filename)
        if encoded != resp.filename:
            disp = f"{resp.content_disposition_type}; filename*=utf-8''{encoded}"
        else:
            disp = f'{resp.content_disposition_type}; filename="{resp.filename}"'
        merged.setdefault("content-disposition", disp)
    merged["content-length"] = str(st.st_size)
    merged.setdefault("last-modified", formatdate(st.st_mtime, usegmt=True))
    etag_base = f"{st.st_mtime}-{st.st_size}".encode()
    etag = f'"{hashlib.md5(etag_base, usedforsecurity=False).hexdigest()}"'
    merged.setdefault("etag", etag)
    return merged


def _raw_with_cookies(
    headers: MutableHeaders, cookies: Sequence[Cookie]
) -> list[tuple[bytes, bytes]]:
    raw = list(headers.raw)
    for cookie in cookies:
        raw.append((b"set-cookie", cookie.to_header_value().encode("latin-1")))
    return raw


def _if_range_allows_range(if_range: str, headers: MutableHeaders) -> bool:
    if if_range.startswith("W/"):
        return False
    return if_range == headers.get("etag") or if_range == headers.get("last-modified")


def _parse_byte_ranges(http_range: str, file_size: int) -> tuple[list[tuple[int, int]] | None, int]:
    """Return (ranges, error_status): error_status is 0 when valid, else 400 or 416."""
    if "=" not in http_range:
        return None, 400
    units, spec = http_range.split("=", 1)
    if units.strip().lower() != "bytes":
        return None, 400
    if spec.count(",") + 1 > FileResponse.max_ranges:
        return [], 0
    ranges: list[tuple[int, int]] = []
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part or part == "-" or "-" not in part:
            continue
        start_s, end_s = (s.strip() for s in part.split("-", 1))
        try:
            start = int(start_s) if start_s else max(file_size - int(end_s), 0)
            end = int(end_s) + 1 if start_s and end_s and int(end_s) < file_size else file_size
        except ValueError:
            continue
        ranges.append((start, end))
    if not ranges:
        return None, 400
    if any(not (0 <= s < file_size) for s, _ in ranges):
        return None, 416
    if any(s >= e for s, e in ranges):
        return None, 400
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


async def _stream_span(fh: BinaryIO, send: _ASGISend, start: int, end: int, *, final: bool) -> None:
    await asyncio.to_thread(fh.seek, start)
    pos = start
    while pos < end:
        chunk = await asyncio.to_thread(fh.read, min(_CHUNK_SIZE, end - pos))
        if not chunk:
            raise RuntimeError("File is shorter than expected.")
        pos += len(chunk)
        await send(
            {"type": "http.response.body", "body": chunk, "more_body": not (final and pos >= end)}
        )


async def send_opened_file(
    send: _ASGISend,
    send_buffered_fn: Callable[..., Awaitable[int]],
    fh: BinaryIO,
    st: os.stat_result,
    resp: Response,
    *,
    file_path: os.PathLike[str] | str,
    method: str,
    req_headers: Headers,
    cookies: Sequence[Cookie],
) -> int:
    """Serve GET/HEAD 200/206/304/400/416 strictly from one opened file handle and fstat."""
    try:
        headers = _build_effective_headers(resp, file_path, st)
        etag_val = headers.get("etag", "")
        if etag_val and if_none_match_hits(req_headers.get("if-none-match", ""), etag_val):
            not_mod = build_not_modified_response(headers, cookies)
            return await send_buffered_fn(send, not_mod, head_request=(method == "HEAD"))

        http_range = req_headers.get("range")
        if_range = req_headers.get("if-range")
        ranges: list[tuple[int, int]] = []
        if http_range is not None and (
            if_range is None or _if_range_allows_range(if_range, headers)
        ):
            parsed, err_status = _parse_byte_ranges(http_range, st.st_size)
            if err_status == 400:
                bad = Response(status=400, body=b"Malformed Range header", media_type="text/plain")
                return await send_buffered_fn(send, bad, head_request=(method == "HEAD"))
            if err_status == 416:
                unsat = Response(
                    status=416, headers=MutableHeaders({"Content-Range": f"bytes */{st.st_size}"})
                )
                return await send_buffered_fn(send, unsat, head_request=(method == "HEAD"))
            ranges = parsed or []

        if not ranges:
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": _raw_with_cookies(headers, cookies),
                }
            )
            if method == "HEAD" or st.st_size == 0:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return 200
            await _stream_span(fh, send, 0, st.st_size, final=True)
            return 200

        if len(ranges) == 1:
            start, end = ranges[0]
            headers["content-range"] = f"bytes {start}-{end - 1}/{st.st_size}"
            headers["content-length"] = str(end - start)
            await send(
                {
                    "type": "http.response.start",
                    "status": 206,
                    "headers": _raw_with_cookies(headers, cookies),
                }
            )
            if method == "HEAD":
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return 206
            await _stream_span(fh, send, start, end, final=True)
            return 206

        boundary = hashlib.sha256(f"{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:16]
        base_ct = headers.get("content-type", "application/octet-stream")
        helper = FileResponse(path=file_path, media_type=base_ct)
        cl, hdr_gen = helper.generate_multipart(ranges, boundary, st.st_size, base_ct)
        headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
        headers["content-length"] = str(cl)
        await send(
            {
                "type": "http.response.start",
                "status": 206,
                "headers": _raw_with_cookies(headers, cookies),
            }
        )
        if method == "HEAD":
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return 206
        for start, end in ranges:
            await send(
                {"type": "http.response.body", "body": hdr_gen(start, end), "more_body": True}
            )
            await _stream_span(fh, send, start, end, final=False)
            await send({"type": "http.response.body", "body": b"\r\n", "more_body": True})
        await send(
            {
                "type": "http.response.body",
                "body": f"--{boundary}--".encode("latin-1"),
                "more_body": False,
            }
        )
        return 206
    finally:
        with contextlib.suppress(OSError):
            fh.close()
