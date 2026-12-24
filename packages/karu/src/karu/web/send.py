"""Pure ASGI response senders for buffered, FileResponse, and streaming/SSE bodies."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping, Sequence
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse

from karu.cookie import Cookie
from karu.web._file_ranges import build_range_error_headers
from karu.web.body import ASGIReceive
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.response import Response

type ASGISend = Callable[[dict[str, Any]], Awaitable[None]]

__all__ = [
    "ASGISend",
    "aclosing_if_supported",
    "build_raw_headers",
    "send_buffered",
    "send_file",
    "send_stream",
]


def build_raw_headers(
    headers: MutableHeaders,
    cookies: Sequence[Cookie],
    *,
    default_media_type: str | None = None,
    body_len: int | None = None,
    include_content_length: bool = True,
) -> list[tuple[bytes, bytes]]:
    """Convert response headers and cookies into ASGI raw header tuples."""
    merged = headers.mutablecopy()
    if default_media_type and "content-type" not in merged:
        merged["content-type"] = default_media_type
    if include_content_length and body_len is not None and "content-length" not in merged:
        merged["content-length"] = str(body_len)
    raw = list(merged.raw)
    for cookie in cookies:
        raw.append((b"set-cookie", cookie.to_header_value().encode("latin-1")))
    return raw


async def send_buffered(
    send: ASGISend,
    resp: Response,
    *,
    head_request: bool,
) -> int:
    """Send a buffered HTTP response, stripping body on HEAD while keeping Content-Length."""
    has_no_body_status = resp.status in (204, 304) or (100 <= resp.status < 200)
    include_cl = not has_no_body_status
    body = b"" if (head_request or has_no_body_status) else resp.body
    body_len = None if has_no_body_status else len(resp.body)
    raw_headers = build_raw_headers(
        resp.headers,
        resp.cookies,
        default_media_type=resp.media_type if not has_no_body_status else None,
        body_len=body_len,
        include_content_length=include_cl,
    )
    await send({"type": "http.response.start", "status": resp.status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})
    return resp.status


async def _not_modified(
    scope: MutableMapping[str, Any], resp: Response, file_resp: FileResponse
) -> Response | None:
    """Return a 304 for a matching ``If-None-Match``, which ``FileResponse`` doesn't check."""
    if resp.status != 200 or str(scope.get("method", "GET")).upper() not in ("GET", "HEAD"):
        return None
    tags = Headers(scope=scope).getlist("if-none-match")
    if not tags:
        return None
    try:
        st = await asyncio.to_thread(os.stat, file_resp.path)
    except FileNotFoundError:
        return None
    # A second FileResponse, so the one that sends the file keeps the stat of the file it opens.
    probe = FileResponse(file_resp.path, headers=file_resp.headers, stat_result=st)
    if not if_none_match_hits(tags, probe.headers["etag"]):
        return None
    headers = file_resp.headers.mutablecopy()
    for name in ("etag", "last-modified"):
        headers.setdefault(name, probe.headers[name])
    return build_not_modified_response(headers)


async def send_file(
    scope: MutableMapping[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
    resp: Response,
    *,
    disconnect_event: asyncio.Event | None = None,
) -> int:
    """Send a file with Starlette's ``FileResponse``, keeping Karu's headers, cookies and 304s."""
    if resp.file_path is None:
        raise ValueError("send_file requires response.file_path to be set.")

    file_resp = FileResponse(
        path=resp.file_path,
        status_code=resp.status,
        media_type=resp.media_type,
        filename=resp.filename,
        content_disposition_type=resp.content_disposition_type,
    )
    extra = resp.headers.mutablecopy()
    for cookie in resp.cookies:
        extra.append("set-cookie", cookie.to_header_value())
    for name in set(extra.keys()):
        del file_resp.headers[name]
    for name, value in extra.items():
        if name != "content-length":
            file_resp.headers.append(name, value)

    not_modified = await _not_modified(scope, resp, file_resp)
    if not_modified is not None:
        return await send_buffered(send, not_modified, head_request=False)

    status = resp.status
    left: int | None = None
    sent = False

    async def _send(message: MutableMapping[str, Any]) -> None:
        nonlocal status, left, sent
        if sent:
            return
        out = dict(message)
        if out["type"] == "http.response.start":
            status = int(out["status"])
            length = Headers(raw=out["headers"]).get("content-length")
            left = None if length is None else int(length)
            if status in (400, 416) and status != resp.status:
                # FileResponse built this error without the headers set above.
                out["headers"] = [*out["headers"], *build_range_error_headers(extra).raw]
        else:
            if left is not None and out["type"] == "http.response.body":
                # A file that grows during the transfer yields more than the length sent above.
                body = out.get("body", b"")[:left]
                left -= len(body)
                out |= {"body": body, "more_body": left > 0 and out.get("more_body", False)}
            sent = not out.get("more_body", False)
        await send(out)

    async def _receive() -> MutableMapping[str, Any]:
        message = await receive()
        # Servers also report a disconnect once the whole response is out: that one is no abort.
        if disconnect_event is not None and message["type"] == "http.disconnect" and not sent:
            disconnect_event.set()
        return message

    await file_resp(scope, _receive, _send)
    return status


async def _produce_stream(
    factory: Callable[[], Any],
    queue: asyncio.Queue[bytes],
) -> None:
    stream_iter = factory()
    async with aclosing_if_supported(stream_iter) as it:
        async for chunk in it:
            await queue.put(chunk)


async def _watch_disconnect(raw_receive: ASGIReceive, disconnect_event: asyncio.Event) -> None:
    seen_body_end = False
    while not disconnect_event.is_set():
        try:
            msg = await raw_receive()
        except Exception:
            disconnect_event.set()
            return
        msg_type = msg.get("type")
        if msg_type == "http.disconnect":
            disconnect_event.set()
            return
        if msg_type == "http.request" and not msg.get("more_body", False):
            if seen_body_end:
                return
            seen_body_end = True
        await asyncio.sleep(0)


async def _cancel_task(task: asyncio.Task[Any]) -> None:
    if not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


async def send_stream(
    send: ASGISend,
    raw_receive: ASGIReceive,
    resp: Response,
    *,
    head_request: bool,
    disconnect_event: asyncio.Event,
    stop_event: asyncio.Event | None = None,
) -> tuple[int, bool]:
    """Stream response chunks in one producer task with prompt disconnect/shutdown cleanup."""
    factory = resp.stream_factory
    if factory is None:
        raise ValueError("send_stream requires response.stream_factory to be set.")

    raw_headers = build_raw_headers(
        resp.headers,
        resp.cookies,
        default_media_type=resp.media_type,
        body_len=None,
        include_content_length=False,
    )
    await send({"type": "http.response.start", "status": resp.status, "headers": raw_headers})
    if head_request:
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return resp.status, disconnect_event.is_set()

    queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)
    producer = asyncio.create_task(_produce_stream(factory, queue))
    watch_task = asyncio.create_task(_watch_disconnect(raw_receive, disconnect_event))
    disconnect_wait = asyncio.create_task(disconnect_event.wait())
    stop_wait: asyncio.Task[Any] | None = (
        asyncio.create_task(stop_event.wait()) if stop_event is not None else None
    )
    waiters: list[asyncio.Task[Any]] = [disconnect_wait]
    if stop_wait is not None:
        waiters.append(stop_wait)

    client_gone = False
    try:
        while True:
            if disconnect_event.is_set():
                client_gone = True
                break
            if stop_event is not None and stop_event.is_set():
                break
            if producer.done():
                while not queue.empty() and not disconnect_event.is_set():
                    await send(
                        {
                            "type": "http.response.body",
                            "body": queue.get_nowait(),
                            "more_body": True,
                        }
                    )
                if disconnect_event.is_set():
                    client_gone = True
                    break
                if producer.cancelled():
                    raise asyncio.CancelledError("Stream producer task was cancelled.")
                exc = producer.exception()
                if exc is not None:
                    raise exc
                break
            get_task: asyncio.Task[bytes] = asyncio.create_task(queue.get())
            try:
                done, _ = await asyncio.wait(
                    [get_task, producer, *waiters],
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except BaseException:
                await _cancel_task(get_task)
                raise
            if get_task not in done:
                await _cancel_task(get_task)
                if disconnect_event.is_set():
                    client_gone = True
                    break
                if stop_event is not None and stop_event.is_set():
                    break
                continue
            item = get_task.result()
            if disconnect_event.is_set():
                client_gone = True
                break
            await send({"type": "http.response.body", "body": item, "more_body": True})
    finally:
        await _cancel_task(producer)
        for task in waiters:
            await _cancel_task(task)
        await _cancel_task(watch_task)

    if not client_gone and not disconnect_event.is_set():
        await send({"type": "http.response.body", "body": b"", "more_body": False})
    return resp.status, client_gone or disconnect_event.is_set()


@contextlib.asynccontextmanager
async def aclosing_if_supported(iterable: Any) -> AsyncGenerator[Any]:
    """Iterate ``iterable`` and call ``aclose()`` on exit when supported."""
    iterator = iterable.__aiter__()
    if hasattr(iterator, "aclose"):
        async with contextlib.aclosing(iterator) as managed:
            yield managed
    else:
        yield iterator
