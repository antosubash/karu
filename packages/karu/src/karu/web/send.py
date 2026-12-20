"""Pure ASGI response senders for buffered, FileResponse, and streaming/SSE bodies."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping, Sequence
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse

from karu.cookie import Cookie
from karu.web._file_send import FileSendContext, open_regular_file, send_opened_file
from karu.web.body import ASGIReceive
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


async def send_file(
    scope: MutableMapping[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
    resp: Response,
    *,
    disconnect_event: asyncio.Event | None = None,
) -> int:
    """Delegate file serving to Starlette FileResponse while preserving Karu headers/cookies."""
    file_path = resp.file_path
    if file_path is None:
        raise ValueError("send_file requires response.file_path to be set.")

    extra_headers = resp.headers.mutablecopy()
    cookies = list(resp.cookies)
    status_seen = resp.status

    async def _wrapped_send(message: MutableMapping[str, Any]) -> None:
        nonlocal status_seen
        out: dict[str, Any] = dict(message)
        if out.get("type") == "http.response.start":
            status_seen = int(out.get("status", resp.status))
            raw: list[tuple[bytes, bytes]] = list(out.get("headers", []))
            existing_names = {k.lower() for k, _ in raw}
            for k_bytes, v_bytes in extra_headers.raw:
                k_low = k_bytes.lower()
                if k_low == b"vary" and b"vary" in existing_names:
                    raw.append((k_bytes, v_bytes))
                elif k_low not in existing_names:
                    raw.append((k_bytes, v_bytes))
                    existing_names.add(k_low)
            for cookie in cookies:
                raw.append((b"set-cookie", cookie.to_header_value().encode("latin-1")))
            out["headers"] = raw
        await send(out)

    method = str(scope.get("method", "GET")).upper()
    req_headers = Headers(scope=scope)
    if method in ("GET", "HEAD") and resp.status == 200:
        opened = await asyncio.to_thread(open_regular_file, file_path)
        if opened is not None:
            fh, st = opened
            raw_ver = str(scope.get("asgi", {}).get("spec_version", "2.0")).split(".")[:2]
            spec_ver = (
                int(raw_ver[0]) if raw_ver and raw_ver[0].isdigit() else 2,
                int(raw_ver[1]) if len(raw_ver) > 1 and raw_ver[1].isdigit() else 0,
            )
            ctx = FileSendContext(
                send=send,
                receive=receive,
                send_buffered=send_buffered,
                method=method,
                req_headers=req_headers,
                cookies=cookies,
                spec_version=spec_ver,
                watch_fn=_watch_disconnect,
                cancel_fn=_cancel_task,
                disconnect_event=disconnect_event,
            )
            return await send_opened_file(ctx, fh, st, resp, file_path)

    init_headers = {
        k: resp.headers[k] for k in ("etag", "last-modified") if k in resp.headers
    } or None
    file_resp = FileResponse(
        path=file_path,
        status_code=resp.status,
        headers=init_headers,
        media_type=resp.media_type,
        filename=resp.filename,
        content_disposition_type=resp.content_disposition_type,
    )
    await file_resp(scope, receive, _wrapped_send)
    return status_seen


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
