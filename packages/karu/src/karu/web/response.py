"""Immutable-friendly Response object and HTTP response builders."""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

from starlette.datastructures import MutableHeaders

from karu._internal.errors import HttpError, ValidationError
from karu._internal.json import encode_json
from karu._internal.scope import current_unit
from karu.cookie import Cookie, forget
from karu.web.redirect import back, is_safe_redirect, redirect, redirect_route
from karu.web.sse import SSEEvent, event_stream, json_stream, stream

type StreamFactory = Callable[[], AsyncIterable[bytes]]

__all__ = [
    "Response",
    "SSEEvent",
    "StreamFactory",
    "abort",
    "abortf",
    "back",
    "created",
    "download",
    "event_stream",
    "fail",
    "file",
    "html",
    "is_safe_redirect",
    "json",
    "json_stream",
    "no_content",
    "redirect",
    "redirect_route",
    "status_phrase",
    "stream",
    "text",
]


def _make_headers(headers: Mapping[str, str] | MutableHeaders | None = None) -> MutableHeaders:
    if isinstance(headers, MutableHeaders):
        return headers.mutablecopy()
    return MutableHeaders() if headers is None else MutableHeaders(headers=dict(headers))


def status_phrase(status: int) -> str:
    """Return the standard HTTP reason phrase for ``status``, defaulting to 'Error'."""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


@dataclass(slots=True)
class Response:
    """Pure Karu HTTP response supporting buffered bodies, streaming/SSE, and FileResponse."""

    status: int = 200
    headers: MutableHeaders = field(default_factory=MutableHeaders)
    body: bytes = b""
    cookies: list[Cookie] = field(default_factory=list)
    stream_factory: StreamFactory | None = None
    file_path: Path | None = None
    filename: str | None = None
    content_disposition_type: str = "attachment"
    media_type: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.headers, MutableHeaders):
            self.headers = _make_headers(self.headers)

    def _clone(self, **changes: Any) -> Response:
        return Response(
            status=changes.get("status", self.status),
            headers=_make_headers(changes.get("headers", self.headers)),
            body=changes.get("body", self.body),
            cookies=list(changes.get("cookies", self.cookies)),
            stream_factory=changes.get("stream_factory", self.stream_factory),
            file_path=changes.get("file_path", self.file_path),
            filename=changes.get("filename", self.filename),
            content_disposition_type=changes.get(
                "content_disposition_type", self.content_disposition_type
            ),
            media_type=changes.get("media_type", self.media_type),
        )

    def with_status(self, status: int) -> Response:
        return self._clone(status=status)

    def with_body(self, body: bytes | str, *, media_type: str | None = None) -> Response:
        data = body.encode("utf-8") if isinstance(body, str) else body
        return self._clone(
            body=data,
            stream_factory=None,
            file_path=None,
            media_type=media_type if media_type is not None else self.media_type,
        )

    def with_header(self, name: str, value: str, *, append: bool = False) -> Response:
        updated = self.headers.mutablecopy()
        if append:
            updated.append(name, value)
        else:
            updated[name] = value
        return self._clone(headers=updated)

    def with_vary(self, value: str) -> Response:
        updated = self.headers.mutablecopy()
        seen: set[str] = set()
        tokens: list[str] = []
        for raw in (*updated.getlist("vary"), value):
            for part in raw.split(","):
                token = part.strip()
                if not token:
                    continue
                low = token.lower()
                if low not in seen:
                    seen.add(low)
                    tokens.append(token)
        if tokens:
            updated["vary"] = ", ".join(tokens)
        return self._clone(headers=updated)

    def with_cookie(self, cookie: Cookie) -> Response:
        cookies = [c for c in self.cookies if c.name != cookie.name]
        cookies.append(cookie)
        return self._clone(cookies=cookies)

    def without_cookie(self, name: str, *, path: str = "/", domain: str | None = None) -> Response:
        return self.with_cookie(forget(name, path=path, domain=domain))


def text(content: str, *, status: int = 200, headers: Mapping[str, str] | None = None) -> Response:
    return Response(
        status=status,
        headers=_make_headers(headers),
        body=content.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
    )


def html(content: str, *, status: int = 200, headers: Mapping[str, str] | None = None) -> Response:
    return Response(
        status=status,
        headers=_make_headers(headers),
        body=content.encode("utf-8"),
        media_type="text/html; charset=utf-8",
    )


def json(data: Any, *, status: int = 200, headers: Mapping[str, str] | None = None) -> Response:
    return Response(
        status=status,
        headers=_make_headers(headers),
        body=encode_json(data),
        media_type="application/json",
    )


def created(
    data: Any = None,
    *,
    location: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Response:
    hdrs = _make_headers(headers)
    if location is not None:
        hdrs["Location"] = location
    if data is None:
        return Response(status=201, headers=hdrs, body=b"")
    return Response(
        status=201,
        headers=hdrs,
        body=encode_json(data),
        media_type="application/json",
    )


def no_content(*, headers: Mapping[str, str] | None = None) -> Response:
    return Response(status=204, headers=_make_headers(headers), body=b"")


def file(
    path: str | Path,
    *,
    media_type: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Response:
    return Response(
        status=200,
        headers=_make_headers(headers),
        file_path=Path(path),
        content_disposition_type="inline",
        media_type=media_type,
    )


def download(
    path: str | Path,
    filename: str | None = None,
    *,
    media_type: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Response:
    target = Path(path)
    return Response(
        status=200,
        headers=_make_headers(headers),
        file_path=target,
        filename=filename if filename is not None else target.name,
        content_disposition_type="attachment",
        media_type=media_type,
    )


def _wants_json_from_scope() -> bool:
    unit = current_unit()
    if unit is None or unit.request is None:
        return False
    expects = getattr(unit.request, "expects_json", None)
    return bool(expects()) if callable(expects) else False


def fail(exc: BaseException) -> Response:
    if isinstance(exc, ValidationError):
        return json(
            {"message": exc.detail, "errors": exc.errors},
            status=exc.status_code,
            headers=exc.headers,
        )
    if isinstance(exc, HttpError):
        if _wants_json_from_scope():
            return json({"message": exc.detail}, status=exc.status_code, headers=exc.headers)
        return text(exc.detail, status=exc.status_code, headers=exc.headers)
    if _wants_json_from_scope():
        return json({"message": "Internal Server Error"}, status=500)
    return text("Internal Server Error", status=500)


_ABORT_REASONS: dict[int, str] = {
    400: "bad-request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not-found",
    405: "method-not-allowed",
    408: "request-timeout",
    413: "payload-too-large",
    422: "validation-failed",
    429: "throttled",
}


def abort(status: int, detail: str | None = None, *, reason: str | None = None) -> Response:
    """Build an error response; records an ``X-Karu-Reason`` code (explicit or status-derived).

    Statuses without a built-in code (e.g. 410) get no reason unless ``reason=`` is passed.
    """
    message = status_phrase(status) if detail is None else detail
    code = reason if reason is not None else _ABORT_REASONS.get(status)
    unit = current_unit()
    if code is not None and unit is not None and unit.request is not None:
        setter = getattr(unit.request, "set_reason", None)
        if callable(setter):
            setter(code)
    return (
        json({"message": message}, status=status)
        if _wants_json_from_scope()
        else text(message, status=status)
    )


def abortf(status: int, fmt: str, *args: Any, reason: str | None = None) -> Response:
    return abort(status, fmt % args if args else fmt, reason=reason)


def ensure_response_cookies(resp: Response, cookies: Sequence[Cookie]) -> Response:
    updated = resp
    for item in cookies:
        updated = updated.with_cookie(item)
    return updated
