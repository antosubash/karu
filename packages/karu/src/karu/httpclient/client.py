"""Immutable fluent async HTTP client built on httpx2."""

from __future__ import annotations

import contextlib
import http.cookiejar
import time
import warnings
from collections.abc import AsyncGenerator, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Self

import httpx2

from karu._internal.fakes import resolve_http_transport
from karu._internal.protocols import NoOpTracer
from karu.httpclient._helpers import (
    REDIRECT_LIMIT,
    limit_redirect_body,
    max_retries_for,
    merge_headers,
    prepare_request_kwargs,
    resolve_url,
    send_with_retry,
    stream_with_retry,
)
from karu.httpclient._pool import IDEMPOTENT_HTTP_METHODS, ClientPool
from karu.httpclient._public_only import IPNetwork, PublicOnlyTransport, allowed_networks
from karu.httpclient.errors import HttpRetryWarning
from karu.httpclient.response import HttpResponse
from karu.tracing.context import active_traceparent, active_tracer, extract_url_span_attrs

__all__ = ["DEFAULT_RETRY_STATUSES", "IDEMPOTENT_HTTP_METHODS", "Client", "JsonValue"]

type BodyFormat = Literal["json", "form", "multipart"]
type Attachment = tuple[str, tuple[str | None, bytes | str] | tuple[str | None, bytes | str, str]]
type JsonValue = dict[str, Any] | list[Any] | str | int | float | bool | None

DEFAULT_RETRY_STATUSES: tuple[int, ...] = (429, 500, 502, 503, 504)

# Frames that a warning steps over, so that it points at the line that sent the request.
# A prefix has to be shorter than the file name it matches, so the suffix is left off.
_OWN_FILES = (str(Path(__file__).parent), str(Path(contextlib.__file__).with_suffix("")))


class _NoCookies(http.cookiejar.DefaultCookiePolicy):
    """Refuse to persist Set-Cookie headers across requests on a shared AsyncClient."""

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class HttpRequestFinished:
    """Dispatched when an outgoing ``karu.httpclient`` request finishes or fails."""

    method: str
    url: str
    host: str
    status: int | None
    duration_ms: float
    error: str | None = None


async def _emit_http_finished(
    method: str,
    url: str,
    status: int | None,
    duration_ms: float,
    error: str | None = None,
    *,
    hide_urls: bool = False,
) -> None:
    from urllib.parse import urlsplit

    from karu._internal.scope import current_app

    app = current_app()
    events = getattr(app, "events", None)
    if events is None or not events.has_listeners(HttpRequestFinished):
        return
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    emitted_url = f"{parsed.scheme}://{host}/" if hide_urls and parsed.scheme and host else url
    try:
        await events.dispatch(
            HttpRequestFinished(
                method=method.upper(),
                url=emitted_url,
                host=host,
                status=status,
                duration_ms=round(duration_ms, 3),
                error=error,
            )
        )
    except Exception as exc:
        reporter = getattr(app, "error_reporter", None)
        if reporter is not None:
            await reporter.report(exc, phase="httpclient.event")


@dataclass(frozen=True, slots=True)
class Client:
    """Immutable, fluent async HTTP client with safe defaults."""

    _base_url: str = ""
    _url_params: tuple[tuple[str, str], ...] = ()
    _headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    _auth: tuple[str, str] | None = field(default=None, repr=False)
    _body_format: BodyFormat = "json"
    _attachments: tuple[Attachment, ...] = ()
    _timeout: float = 30.0
    _connect_timeout: float = 10.0
    _max_response_bytes: int | None = None
    _retry_times: int = 0
    _retry_backoff: float = 0.05
    _retry_on: tuple[int, ...] = DEFAULT_RETRY_STATUSES
    _retry_non_idempotent: bool | None = None
    _follow_redirects: bool = False
    _transport: httpx2.AsyncBaseTransport | None = None
    _public_only: tuple[IPNetwork, ...] | None = None
    _hide_urls: bool = False
    _pool: ClientPool = field(default_factory=ClientPool, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._public_only is not None and self._transport is not None:
            raise ValueError("public_only() can't check the connections of a with_transport().")
        if self._hide_urls and self._follow_redirects:
            raise ValueError("A client that hides URLs can't follow redirects.")

    @property
    def _client(self) -> httpx2.AsyncClient | None:
        return self._pool.client

    def _clone(self, **changes: Any) -> Self:
        return replace(self, **changes)

    def base_url(self, url: str) -> Self:
        return self._clone(_base_url=url)

    def with_url_parameters(self, **params: Any) -> Self:
        merged = dict(self._url_params)
        for key, value in params.items():
            merged[key] = str(value)
        return self._clone(_url_params=tuple(merged.items()))

    def with_headers(self, mapping: Mapping[str, str]) -> Self:
        new = {key: str(value) for key, value in mapping.items()}
        return self._clone(_headers=tuple(merge_headers(dict(self._headers), new).items()))

    def with_header(self, key: str, value: str) -> Self:
        return self.with_headers({key: value})

    def accept_json(self) -> Self:
        return self.with_header("Accept", "application/json")

    def with_token(self, token: str, scheme: str = "Bearer") -> Self:
        return self.with_header("Authorization", f"{scheme} {token}")

    def with_basic_auth(self, username: str, password: str) -> Self:
        return self._clone(_auth=(username, password))

    def as_form(self) -> Self:
        return self._clone(_body_format="form")

    def as_json(self) -> Self:
        return self._clone(_body_format="json")

    def as_multipart(self) -> Self:
        return self._clone(_body_format="multipart")

    def attach(
        self,
        name: str,
        content: bytes | str,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> Self:
        resolved_name = filename if filename is not None else name
        spec: tuple[str | None, bytes | str] | tuple[str | None, bytes | str, str]
        spec = (
            (resolved_name, content, content_type)
            if content_type is not None
            else (resolved_name, content)
        )
        return self._clone(
            _body_format="multipart", _attachments=(*self._attachments, (name, spec))
        )

    def timeout(self, seconds: float) -> Self:
        return self._clone(_timeout=seconds)

    def connect_timeout(self, seconds: float) -> Self:
        return self._clone(_connect_timeout=seconds)

    def max_response_bytes(self, limit: int | None) -> Self:
        if limit is not None and (isinstance(limit, bool) or limit < 1):
            raise ValueError("max_response_bytes must be a positive integer or None.")
        return self._clone(_max_response_bytes=limit)

    def retry(
        self,
        times: int,
        *,
        backoff: float = 0.05,
        retry_on: tuple[int, ...] = DEFAULT_RETRY_STATUSES,
        allow_non_idempotent: bool | None = None,
    ) -> Self:
        """Retry a request that fails to connect or answers with a status in ``retry_on``.

        A ``POST`` or ``PATCH`` may have taken effect before it failed, so it is sent once
        unless ``allow_non_idempotent`` is true. Left unset, sending one raises
        :class:`HttpRetryWarning`; pass ``False`` to say that sending it once is intended.
        """
        return self._clone(
            _retry_times=max(0, times),
            _retry_backoff=backoff,
            _retry_on=retry_on,
            _retry_non_idempotent=allow_non_idempotent,
        )

    def with_follow_redirects(self, flag: bool = True) -> Self:
        return self._clone(_follow_redirects=flag)

    def public_only(
        self, *, allow: Iterable[str | IPNetwork] = (), hide_urls: bool = False
    ) -> Self:
        """Refuse to connect to anything but public addresses, for URLs that users supply.

        A request to a loopback, private, link-local or other special address raises
        :class:`BlockedAddressError`, redirects included, and environment proxies are not used.
        ``allow`` lists networks to accept too, such as ``"127.0.0.0/8"`` in development.

        ``hide_urls`` is for addresses that are secrets themselves, as those of many webhooks are:
        ``httpx2`` logs each address at INFO, and then without its path and query.
        """
        # A pool of its own, so that close() leaves the connections of this client alone.
        return self._clone(
            _public_only=allowed_networks(allow), _hide_urls=hide_urls, _pool=ClientPool()
        )

    def with_transport(self, transport: httpx2.AsyncBaseTransport | None) -> Self:
        return self._clone(_transport=transport, _pool=ClientPool())

    def _build_client(self, transport: httpx2.AsyncBaseTransport | None) -> httpx2.AsyncClient:
        # The test fake passes its own transport here, and it connects to nothing.
        if transport is None and self._public_only is not None:
            transport = PublicOnlyTransport(self._public_only, hide_urls=self._hide_urls)
        return httpx2.AsyncClient(
            follow_redirects=False,
            transport=transport,
            cookies=http.cookiejar.CookieJar(policy=_NoCookies()),
            event_hooks={"response": [limit_redirect_body]},
        )

    def _acquire_client(self) -> tuple[httpx2.AsyncClient, bool]:
        if self._transport is None and (transport := resolve_http_transport()) is not None:
            return self._build_client(transport), True
        return self._pool.get_or_create(lambda: self._build_client(self._transport)), False

    def _prepare(self, url: str, kwargs: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        target = resolve_url(url, self._base_url, self._url_params)
        prepared = prepare_request_kwargs(
            default_headers=self._headers,
            auth=self._auth,
            body_format=self._body_format,
            attachments=self._attachments,
            base_url=self._base_url,
            target_url=target,
            **kwargs,
        )
        prepared["timeout"] = httpx2.Timeout(self._timeout, connect=self._connect_timeout)
        prepared["follow_redirects"] = self._follow_redirects
        if self._follow_redirects and self._max_response_bytes:
            # With the request, because clones with other limits share the connection pool.
            prepared["extensions"] = {REDIRECT_LIMIT: self._max_response_bytes}
        return target, prepared

    def _inject_traceparent(self, kwargs: dict[str, Any]) -> None:
        tp = active_traceparent()
        if tp is None:
            return
        headers = kwargs.get("headers")
        if headers is None:
            kwargs["headers"] = {"traceparent": tp}
            return
        if not any(k.lower() == "traceparent" for k in headers):
            headers["traceparent"] = tp

    @contextlib.asynccontextmanager
    async def _traced_call(
        self, method: str, url: str, req_kwargs: Mapping[str, Any]
    ) -> AsyncGenerator[tuple[dict[str, Any], Any]]:
        """Yield the retry helpers' arguments and the span (or ``None``) for one call."""
        target, kwargs = self._prepare(url, req_kwargs)
        upper = method.upper()
        client, ephemeral = self._acquire_client()
        tracer = active_tracer()
        repeat_any = bool(self._retry_non_idempotent)
        call = {
            "client": client,
            "method": upper,
            "url": target,
            "kwargs": kwargs,
            "max_retries": max_retries_for(upper, self._retry_times, repeat_any),
            "retry_backoff": self._retry_backoff,
            "retry_on": self._retry_on,
            "max_response_bytes": self._max_response_bytes,
        }
        try:
            span_cm: Any = (
                contextlib.nullcontext(None)
                if isinstance(tracer, NoOpTracer)
                else tracer.start_span("http.client", extract_url_span_attrs(upper, target))
            )
            async with span_cm as span:
                if self._public_only is None:
                    self._inject_traceparent(kwargs)
                try:
                    yield call, span
                except BaseException as exc:
                    if span is not None:
                        span.record_exception(exc)
                    raise
        finally:
            if ephemeral:
                await client.aclose()

    def _warn_if_not_retried(self, method: str) -> None:
        upper = method.upper()
        unsaid = self._retry_non_idempotent is None
        if self._retry_times and unsaid and upper not in IDEMPOTENT_HTTP_METHODS:
            warnings.warn(
                f"retry() does not repeat a {upper} request. Pass allow_non_idempotent=True "
                "if sending it twice is safe, or False to send it once without this warning.",
                HttpRetryWarning,
                skip_file_prefixes=_OWN_FILES,
            )

    async def send(self, method: str, url: str, **req_kwargs: Any) -> HttpResponse:
        self._warn_if_not_retried(method)
        started = time.perf_counter()
        async with self._traced_call(method, url, req_kwargs) as (call, span):
            resolved_url = str(call.get("url", url))
            try:
                resp = await send_with_retry(**call)
            except Exception as exc:
                ms = (time.perf_counter() - started) * 1000.0
                await _emit_http_finished(
                    method,
                    resolved_url,
                    None,
                    ms,
                    f"{type(exc).__name__}: {exc}",
                    hide_urls=self._hide_urls,
                )
                raise
            if span is not None:
                span.set_attribute("http.response.status_code", resp.status)
            ms = (time.perf_counter() - started) * 1000.0
            await _emit_http_finished(
                method, resolved_url, resp.status, ms, hide_urls=self._hide_urls
            )
            return resp

    @contextlib.asynccontextmanager
    async def stream(
        self,
        method: str,
        url: str,
        **req_kwargs: Any,
    ) -> AsyncGenerator[HttpResponse]:
        self._warn_if_not_retried(method)
        started = time.perf_counter()
        async with self._traced_call(method, url, req_kwargs) as (call, span):
            resolved_url = str(call.get("url", url))
            emitted = False
            try:
                async with stream_with_retry(**call) as resp:
                    if span is not None:
                        span.set_attribute("http.response.status_code", resp.status)
                    ms = (time.perf_counter() - started) * 1000.0
                    emitted = True
                    await _emit_http_finished(
                        method, resolved_url, resp.status, ms, hide_urls=self._hide_urls
                    )
                    yield resp
            except Exception as exc:
                if not emitted:
                    ms = (time.perf_counter() - started) * 1000.0
                    await _emit_http_finished(
                        method,
                        resolved_url,
                        None,
                        ms,
                        f"{type(exc).__name__}: {exc}",
                        hide_urls=self._hide_urls,
                    )
                raise

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("DELETE", url, **kwargs)

    async def head(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("HEAD", url, **kwargs)

    async def options(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.send("OPTIONS", url, **kwargs)

    async def get_json(self, url: str, **kwargs: Any) -> JsonValue:
        return (await self.get(url, **kwargs)).ensure_successful().json()

    async def post_json(self, url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
        """POST (optionally ``payload`` as the JSON body) and return the parsed JSON reply."""
        if payload is not None:
            kwargs["json"] = payload
        return (await self.post(url, **kwargs)).ensure_successful().json()

    async def put_json(self, url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
        """PUT (optionally ``payload`` as the JSON body) and return the parsed JSON reply."""
        if payload is not None:
            kwargs["json"] = payload
        return (await self.put(url, **kwargs)).ensure_successful().json()

    async def patch_json(self, url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
        """PATCH (optionally ``payload`` as the JSON body) and return the parsed JSON reply."""
        if payload is not None:
            kwargs["json"] = payload
        return (await self.patch(url, **kwargs)).ensure_successful().json()

    async def delete_json(self, url: str, **kwargs: Any) -> JsonValue:
        resp = (await self.delete(url, **kwargs)).ensure_successful()
        if resp.status == 204 or not resp.body.strip():
            return None
        return resp.json()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await self._pool.close()
