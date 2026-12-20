"""Single-open conditional and range-aware file delivery for send_file()."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import stat
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from email.utils import formatdate
from mimetypes import guess_type
from typing import Any, BinaryIO
from urllib.parse import quote

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse

from karu.cookie import Cookie
from karu.web._file_ranges import (
    build_range_error_headers,
    if_range_allows_range,
    parse_byte_ranges,
)
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.response import Response

type _ASGISend = Callable[[dict[str, Any]], Awaitable[None]]
_CHUNK_SIZE = 64 * 1024

__all__ = ["open_regular_file", "send_opened_file"]


def open_regular_file(path: os.PathLike[str] | str) -> tuple[BinaryIO, os.stat_result] | None:
    """Open path non-blockingly once and return (handle, fstat) for regular files, else None."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        return os.fdopen(fd, "rb"), st
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise


def _default_media_type(resp: Response, file_path: os.PathLike[str] | str) -> str:
    media = (
        resp.media_type
        or guess_type(resp.filename or str(file_path))[0]
        or "application/octet-stream"
    )
    if media.startswith("text/") and "charset=" not in media.lower():
        media = f"{media}; charset=utf-8"
    return media


def _build_effective_headers(
    resp: Response,
    file_path: os.PathLike[str] | str,
    st: os.stat_result,
) -> MutableHeaders:
    merged = resp.headers.mutablecopy()
    merged.setdefault("content-type", _default_media_type(resp, file_path))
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


async def _stream_span(
    fh: BinaryIO,
    send: _ASGISend,
    start: int,
    end: int,
    *,
    final: bool,
    disconnect_event: asyncio.Event | None = None,
) -> bool:
    await asyncio.to_thread(fh.seek, start)
    pos = start
    while pos < end:
        if disconnect_event is not None and disconnect_event.is_set():
            return True
        chunk = await asyncio.to_thread(fh.read, min(_CHUNK_SIZE, end - pos))
        if not chunk:
            raise RuntimeError("File is shorter than expected.")
        pos += len(chunk)
        await send(
            {"type": "http.response.body", "body": chunk, "more_body": not (final and pos >= end)}
        )
    return False


async def _send_body_with_disconnect(
    receive: Any,
    spec_version: tuple[int, int],
    watch_fn: Callable[[Any, asyncio.Event], Coroutine[Any, Any, None]],
    cancel_fn: Callable[[asyncio.Task[Any]], Awaitable[None]],
    coro_fn: Callable[[asyncio.Event | None], Awaitable[Any]],
    *,
    disconnect_event: asyncio.Event | None = None,
) -> None:
    if spec_version >= (2, 4):
        await coro_fn(disconnect_event)
        return
    event = disconnect_event if disconnect_event is not None else asyncio.Event()
    watch_task = asyncio.create_task(watch_fn(receive, event))
    try:
        await coro_fn(event)
    finally:
        await cancel_fn(watch_task)


async def send_opened_file(
    send: _ASGISend,
    receive: Any,
    send_buffered_fn: Callable[..., Awaitable[int]],
    fh: BinaryIO,
    st: os.stat_result,
    resp: Response,
    *,
    file_path: os.PathLike[str] | str,
    method: str,
    req_headers: Headers,
    cookies: Sequence[Cookie],
    spec_version: tuple[int, int],
    watch_fn: Callable[[Any, asyncio.Event], Coroutine[Any, Any, None]],
    cancel_fn: Callable[[asyncio.Task[Any]], Awaitable[None]],
    disconnect_event: asyncio.Event | None = None,
) -> int:
    """Serve GET/HEAD 200/206/304/400/416 strictly from one opened file handle and fstat."""
    try:
        headers = _build_effective_headers(resp, file_path, st)
        etag_val = headers.get("etag", "")
        if etag_val and if_none_match_hits(req_headers.getlist("if-none-match"), etag_val):
            not_mod = build_not_modified_response(headers, cookies)
            return await send_buffered_fn(send, not_mod, head_request=(method == "HEAD"))

        http_range = req_headers.get("range") if method == "GET" else None
        if_range = req_headers.get("if-range")
        ranges: list[tuple[int, int]] = []
        if http_range is not None and (
            if_range is None or if_range_allows_range(if_range, headers)
        ):
            parsed, err_status = parse_byte_ranges(http_range, st.st_size)
            if err_status == 400:
                bad = Response(
                    status=400,
                    headers=build_range_error_headers(resp),
                    body=b"Malformed Range header",
                    media_type="text/plain; charset=utf-8",
                )
                bad.cookies = list(cookies)
                return await send_buffered_fn(send, bad, head_request=False)
            if err_status == 416:
                unsat = Response(
                    status=416,
                    headers=build_range_error_headers(
                        resp, {"Content-Range": f"bytes */{st.st_size}"}
                    ),
                )
                unsat.cookies = list(cookies)
                return await send_buffered_fn(send, unsat, head_request=False)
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
            await _send_body_with_disconnect(
                receive,
                spec_version,
                watch_fn,
                cancel_fn,
                lambda ev: _stream_span(fh, send, 0, st.st_size, final=True, disconnect_event=ev),
                disconnect_event=disconnect_event,
            )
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
            await _send_body_with_disconnect(
                receive,
                spec_version,
                watch_fn,
                cancel_fn,
                lambda ev: _stream_span(fh, send, start, end, final=True, disconnect_event=ev),
                disconnect_event=disconnect_event,
            )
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

        async def _send_multi(ev: asyncio.Event | None) -> None:
            for start, end in ranges:
                if ev is not None and ev.is_set():
                    return
                await send(
                    {"type": "http.response.body", "body": hdr_gen(start, end), "more_body": True}
                )
                if await _stream_span(fh, send, start, end, final=False, disconnect_event=ev):
                    return
                await send({"type": "http.response.body", "body": b"\r\n", "more_body": True})
            await send(
                {
                    "type": "http.response.body",
                    "body": f"--{boundary}--".encode("latin-1"),
                    "more_body": False,
                }
            )

        await _send_body_with_disconnect(
            receive,
            spec_version,
            watch_fn,
            cancel_fn,
            _send_multi,
            disconnect_event=disconnect_event,
        )
        return 206
    finally:
        with contextlib.suppress(OSError):
            fh.close()
