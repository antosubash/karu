"""Server-Sent Events (SSE) framing and streaming response builders."""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu._internal.json import encode_json, encode_json_str

if TYPE_CHECKING:
    from karu.web.response import Response

__all__ = ["SSEEvent", "event_stream", "format_sse_item", "json_stream", "stream"]


def _strip_crlf(value: str, field_name: str) -> str:
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"SSE {field_name} must not contain CR, LF, or NUL characters.")
    return value


@dataclass(frozen=True, slots=True)
class SSEEvent:
    """Structured Server-Sent Event frame."""

    data: Any = ""
    event: str | None = None
    id: str | None = None
    retry: int | None = None
    comment: str | None = None

    @property
    def is_message(self) -> bool:
        """False for a bare comment, id or retry, which the browser must not dispatch."""
        return (
            self.data != ""
            or self.event is not None
            or (self.comment is None and self.id is None and self.retry is None)
        )


def _encode_data(data: Any) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8")
    if isinstance(data, str):
        return data
    return encode_json_str(data)


def format_sse_item(item: Any) -> bytes:
    """Encode an SSEEvent, string, bytes, or JSON-serializable object as an SSE frame."""
    lines: list[str] = []
    if isinstance(item, SSEEvent):
        if item.comment is not None:
            for line in item.comment.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
                lines.append(f": {line}")
        if item.id is not None:
            lines.append(f"id: {_strip_crlf(item.id, 'id')}")
        if item.event is not None:
            lines.append(f"event: {_strip_crlf(item.event, 'event')}")
        if item.retry is not None:
            lines.append(f"retry: {int(item.retry)}")
        if not item.is_message:
            return ("\n".join(lines) + "\n\n").encode("utf-8")
        payload = _encode_data(item.data)
    else:
        payload = _encode_data(item)

    normalized = payload.replace("\r\n", "\n").replace("\r", "\n")
    for line in normalized.split("\n"):
        lines.append(f"data: {line}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def _stream_response(
    gen: AsyncIterable[Any],
    encode: Callable[[Any], bytes],
    *,
    status: int,
    media_type: str,
    headers: Mapping[str, str] | None,
) -> Response:
    from karu.web.response import Response, _make_headers
    from karu.web.send import aclosing_if_supported

    async def _factory() -> AsyncIterable[bytes]:
        async with aclosing_if_supported(gen) as managed:
            async for item in managed:
                yield encode(item)

    return Response(
        status=status,
        headers=_make_headers(headers),
        stream_factory=_factory,
        media_type=media_type,
    )


def _encode_chunk(chunk: bytes | str) -> bytes:
    return chunk.encode("utf-8") if isinstance(chunk, str) else chunk


def stream(
    gen: AsyncIterable[bytes | str],
    *,
    status: int = 200,
    media_type: str = "application/octet-stream",
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Stream raw bytes or UTF-8 string chunks lazily."""
    return _stream_response(
        gen, _encode_chunk, status=status, media_type=media_type, headers=headers
    )


def json_stream(
    gen: AsyncIterable[Any],
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Stream newline-delimited JSON (NDJSON) items."""
    return _stream_response(
        gen,
        lambda item: encode_json(item) + b"\n",
        status=status,
        media_type="application/x-ndjson",
        headers=headers,
    )


def event_stream(
    gen: AsyncIterable[Any],
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Stream Server-Sent Events with anti-buffering headers."""
    resp = _stream_response(
        gen,
        format_sse_item,
        status=status,
        media_type="text/event-stream; charset=utf-8",
        headers=headers,
    )
    resp.headers.setdefault("Cache-Control", "no-cache")
    resp.headers.setdefault("X-Accel-Buffering", "no")
    return resp
