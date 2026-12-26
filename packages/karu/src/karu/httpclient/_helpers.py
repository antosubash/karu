"""Internal helpers for karu.httpclient (multipart encoding, retries, transport errors)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any
from urllib.parse import quote, urlsplit

import httpx2

from karu._internal.fakes import active_http_fake
from karu.httpclient._pool import IDEMPOTENT_HTTP_METHODS
from karu.httpclient.errors import HttpConnectionError, request_target
from karu.httpclient.response import HttpResponse

__all__ = [
    "REDIRECT_LIMIT",
    "active_http_fake",
    "format_transport_error",
    "limit_redirect_body",
    "max_retries_for",
    "merge_headers",
    "multipart_fields",
    "prepare_request_kwargs",
    "resolve_url",
    "send_with_retry",
    "stream_with_retry",
]

REDIRECT_LIMIT = "karu_redirect_limit"
"""The request extension with the bytes that the body of a followed redirect may have."""

_URL_PARAM_RE = re.compile(r"\{([^{}]+)\}")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_CROSS_ORIGIN_STRIP_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    resolved_port = port if port is not None else _DEFAULT_PORTS[scheme]
    return (scheme, parts.hostname.lower().strip("[]"), resolved_port)


def _is_cross_origin(base_url: str, target_url: str) -> bool:
    if not base_url:
        return False
    base_origin = _origin_tuple(base_url)
    target_origin = _origin_tuple(target_url)
    if base_origin is None or target_origin is None:
        return False
    return base_origin != target_origin


def max_retries_for(method: str, retry_times: int, allow_non_idempotent: bool) -> int:
    if allow_non_idempotent or method.upper() in IDEMPOTENT_HTTP_METHODS:
        return retry_times
    return 0


def format_transport_error(
    exc: httpx2.TransportError, method: str, url: str
) -> HttpConnectionError:
    message = str(exc) or type(exc).__name__
    with suppress(RuntimeError):  # it knows no request
        url = str(exc.request.url)  # after a redirect, another one than was asked for
    return HttpConnectionError(f"{message} ({request_target(method, url)})")


def multipart_fields(data: Any) -> list[tuple[str, tuple[None, str]]]:
    """Convert form mapping or pair sequence into httpx2 multipart field tuples."""
    pairs: list[tuple[str, Any]]
    if isinstance(data, Mapping):
        pairs = [(str(k), v) for k, v in data.items()]
    elif isinstance(data, Sequence) and not isinstance(data, (str, bytes, bytearray)):
        pairs = []
        for item in data:
            if isinstance(item, tuple) and len(item) == 2:
                pairs.append((str(item[0]), item[1]))
            else:
                return []
    else:
        return []

    fields: list[tuple[str, tuple[None, str]]] = []
    for key, value in pairs:
        if isinstance(value, (list, tuple)):
            for item in value:
                fields.append((key, (None, str(item))))
        else:
            fields.append((key, (None, str(value))))
    return fields


def _refuse_other_paths(template: str, url: str) -> None:
    """Refuse parameters that make an empty, ``.`` or ``..`` segment, which changes the path."""
    # Quoted values hold no "/", "?" or "#", so both paths have the same segments.
    paths = (re.split(r"[?#]", each, maxsplit=1)[0].split("/") for each in (template, url))
    for before, after in zip(*paths, strict=True):
        if after != before and after in ("", ".", ".."):
            raise ValueError(f"URL parameters can't make the path segment {after!r}.")


def resolve_url(url: str, base_url: str, url_params: tuple[tuple[str, str], ...]) -> str:
    params = dict(url_params)
    if params:
        template = url
        url = _URL_PARAM_RE.sub(
            lambda m: quote(params[m.group(1)], safe="") if m.group(1) in params else m.group(0),
            template,
        )
        _refuse_other_paths(template, url)
    if url.startswith(("http://", "https://")) or not base_url:
        return url
    return f"{base_url.rstrip('/')}/{url.lstrip('/')}"


def merge_headers(headers: Mapping[str, str], new: Mapping[str, str]) -> dict[str, str]:
    """Return ``headers`` with ``new`` added; names match in any case, so none is sent twice."""
    added = dict(new)
    replaced = {name.lower() for name in added}
    return {k: v for k, v in headers.items() if k.lower() not in replaced} | added


def prepare_request_kwargs(
    *,
    default_headers: tuple[tuple[str, str], ...],
    auth: tuple[str, str] | None,
    body_format: str,
    attachments: tuple[Any, ...],
    base_url: str = "",
    target_url: str = "",
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    json: Any = None,
    data: Any = None,
    content: bytes | str | None = None,
    files: Any = None,
) -> dict[str, Any]:
    cross_origin = _is_cross_origin(base_url, target_url)
    if cross_origin:
        req_headers = {
            k: v for k, v in default_headers if k.lower() not in _CROSS_ORIGIN_STRIP_HEADERS
        }
        effective_auth = None
    else:
        req_headers = dict(default_headers)
        effective_auth = auth
    if headers:
        req_headers = merge_headers(req_headers, headers)
    kwargs: dict[str, Any] = {}
    if req_headers:
        kwargs["headers"] = req_headers
    if params is not None:
        kwargs["params"] = params
    if effective_auth is not None:
        kwargs["auth"] = httpx2.BasicAuth(*effective_auth)
    if content is not None:
        kwargs["content"] = content
    has_files = files is not None or bool(attachments)
    if json is not None:
        kwargs["json"] = json
    elif data is not None:
        if body_format == "json" and isinstance(data, Mapping):
            kwargs["json"] = data
        elif body_format == "multipart" and not has_files:
            fields = multipart_fields(data)
            kwargs["files" if fields else "data"] = fields if fields else data
        else:
            kwargs["data"] = data
    if files is not None:
        kwargs["files"] = files
    elif attachments:
        kwargs["files"] = list(attachments)
    return kwargs


async def limit_redirect_body(raw: httpx2.Response) -> None:
    """Read the body of a redirect that is followed up to the limit: httpx2 would read all of it."""
    limit = raw.request.extensions.get(REDIRECT_LIMIT)
    if limit is not None and raw.has_redirect_location:
        await HttpResponse(raw, max_bytes=limit).aread()


async def _read_bounded_response(raw: httpx2.Response, limit: int) -> HttpResponse:
    await HttpResponse(raw, max_bytes=limit).aread()
    return HttpResponse(raw)


async def send_with_retry(
    client: httpx2.AsyncClient,
    method: str,
    url: str,
    kwargs: dict[str, Any],
    *,
    max_retries: int,
    retry_backoff: float,
    retry_on: tuple[int, ...],
    max_response_bytes: int | None = None,
) -> HttpResponse:
    for attempt in range(max_retries + 1):
        try:
            if max_response_bytes is not None:
                should_retry = False
                async with client.stream(method, url, **kwargs) as raw:
                    if raw.status_code in retry_on and attempt < max_retries:
                        should_retry = True
                    else:
                        return await _read_bounded_response(raw, max_response_bytes)
                if should_retry:
                    await asyncio.sleep(retry_backoff * (2**attempt))
                    continue
            raw = await client.request(method, url, **kwargs)
        except httpx2.TransportError as exc:
            if attempt < max_retries:
                await asyncio.sleep(retry_backoff * (2**attempt))
                continue
            raise format_transport_error(exc, method, url) from exc
        if raw.status_code in retry_on and attempt < max_retries:
            await asyncio.sleep(retry_backoff * (2**attempt))
            continue
        return HttpResponse(raw)
    raise HttpConnectionError("HTTP request failed without a response.")


@asynccontextmanager
async def stream_with_retry(
    client: httpx2.AsyncClient,
    method: str,
    url: str,
    kwargs: dict[str, Any],
    *,
    max_retries: int,
    retry_backoff: float,
    retry_on: tuple[int, ...],
    max_response_bytes: int | None = None,
) -> AsyncGenerator[HttpResponse]:
    stream_cm: Any = None
    raw: httpx2.Response | None = None
    for attempt in range(max_retries + 1):
        stream_cm = client.stream(method, url, **kwargs)
        try:
            raw = await stream_cm.__aenter__()
        except httpx2.TransportError as exc:
            if attempt < max_retries:
                await asyncio.sleep(retry_backoff * (2**attempt))
                continue
            raise format_transport_error(exc, method, url) from exc
        if raw.status_code in retry_on and attempt < max_retries:
            await stream_cm.__aexit__(None, None, None)
            stream_cm = raw = None
            await asyncio.sleep(retry_backoff * (2**attempt))
            continue
        break
    if raw is None or stream_cm is None:
        raise HttpConnectionError("HTTP request failed without a response.")
    try:
        yield HttpResponse(raw, max_bytes=max_response_bytes)
    except httpx2.TransportError as exc:
        await stream_cm.__aexit__(type(exc), exc, exc.__traceback__)
        raise format_transport_error(exc, method, url) from exc
    except BaseException as exc:
        await stream_cm.__aexit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        await stream_cm.__aexit__(None, None, None)
