"""Immutable-friendly Response object and HTTP response builders."""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable, Mapping
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from mimetypes import guess_type
from pathlib import Path
from typing import Any, NoReturn

from starlette.datastructures import MutableHeaders

from karu._internal.errors import HttpError
from karu._internal.json import encode_client_json
from karu.cookie import Cookie, forget
from karu.web.redirect import back, encode_location, is_safe_redirect, redirect, redirect_route
from karu.web.sse import SSEEvent, event_stream, json_stream, stream

type StreamFactory = Callable[[], AsyncIterable[bytes]]

__all__ = [
    "Response",
    "SSEEvent",
    "StreamFactory",
    "abort",
    "back",
    "created",
    "download",
    "event_stream",
    "fail",
    "file",
    "html",
    "is_safe_redirect",
    "json_response",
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
        return _EXTRA_PHRASES.get(status, "Error")


_EXTRA_PHRASES: dict[int, str] = {419: "Page Expired"}


@dataclass(slots=True, kw_only=True, init=False)
class Response:
    """Pure Karu HTTP response supporting buffered bodies, streaming/SSE, and FileResponse.

    Its fields are passed by name: ``Response(body=data, media_type="application/xml")``.
    """

    status: int = 200
    headers: MutableHeaders = field(default_factory=MutableHeaders)
    body: bytes = b""
    cookies: list[Cookie] = field(default_factory=list)
    stream_factory: StreamFactory | None = None
    file_path: Path | None = None
    filename: str | None = None
    content_disposition_type: str = "attachment"
    media_type: str | None = None

    def __init__(
        self,
        *,
        status: int = 200,
        headers: Mapping[str, str] | MutableHeaders | None = None,
        body: bytes = b"",
        cookies: list[Cookie] | None = None,
        stream_factory: StreamFactory | None = None,
        file_path: Path | None = None,
        filename: str | None = None,
        content_disposition_type: str = "attachment",
        media_type: str | None = None,
    ) -> None:
        self.status = status
        self.headers = headers if isinstance(headers, MutableHeaders) else _make_headers(headers)
        self.body = body
        self.cookies = [] if cookies is None else cookies
        self.stream_factory = stream_factory
        self.file_path = file_path
        self.filename = filename
        self.content_disposition_type = content_disposition_type
        self.media_type = media_type

    def __post_init__(self) -> None:
        if not isinstance(self.headers, MutableHeaders):
            self.headers = _make_headers(self.headers)

    def _clone(self, **changes: Any) -> Response:
        if "headers" not in changes:
            changes["headers"] = self.headers.mutablecopy()
        if "cookies" not in changes:
            changes["cookies"] = list(self.cookies)
        if type(self) is not Response:
            return replace(self, **changes)
        # Several middleware copy every response, and replace() takes three times as long.
        copy = Response(
            status=self.status,
            headers=changes.pop("headers"),
            body=self.body,
            cookies=changes.pop("cookies"),
            stream_factory=self.stream_factory,
            file_path=self.file_path,
            filename=self.filename,
            content_disposition_type=self.content_disposition_type,
            media_type=self.media_type,
        )
        for name, value in changes.items():
            setattr(copy, name, value)
        return copy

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
        """Add names to ``Vary``, separated by commas. Those it already has are left out."""
        if "," not in value:
            raw = self.headers.raw
            if not any(k == b"vary" for k, _ in raw):
                if name := value.strip():
                    return self._clone(
                        headers=MutableHeaders(raw=[*raw, (b"vary", name.encode("latin-1"))])
                    )
                return self._clone()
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


def is_html(resp: Response) -> bool:
    """Return whether ``resp`` is an HTML page."""
    content_type: str | None = None
    for name, value in resp.headers.raw:
        if name == b"content-type":
            content_type = value.decode("latin-1")
            break
    if not content_type:
        content_type = resp.media_type
        if content_type is None and resp.file_path is not None:  # sent with the type of its name
            content_type = guess_type(resp.filename or resp.file_path)[0]
    return bool(content_type) and content_type.lower().startswith("text/html")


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


def json_response(
    data: Any, *, status: int = 200, headers: Mapping[str, str] | None = None
) -> Response:
    return Response(
        status=status,
        headers=_make_headers(headers),
        body=encode_client_json(data),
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
        hdrs["Location"] = encode_location(location)
    if data is None:
        return Response(status=201, headers=hdrs, body=b"")
    return Response(
        status=201,
        headers=hdrs,
        body=encode_client_json(data),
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


def fail(exc: BaseException) -> NoReturn:
    """Raise ``exc`` so it is reported and rendered by the error pipeline (``Errors.render``)."""
    raise exc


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


def abort(status: int, detail: str | None = None, *, reason: str | None = None) -> NoReturn:
    """Raise an ``HttpError``: it always stops the handler.

    The error goes through ``Errors(render=...)`` and the default renderer like any raised
    ``HttpError``, so all error responses share one envelope. ``return abort(...)`` still
    works. ``X-Karu-Reason`` is ``reason=`` or derived from the status (410 has none).
    """
    message = status_phrase(status) if detail is None else detail
    code = reason if reason is not None else _ABORT_REASONS.get(status)
    raise HttpError(message, status_code=status, reason=code)
