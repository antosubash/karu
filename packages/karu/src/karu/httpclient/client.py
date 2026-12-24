"""Immutable fluent async HTTP client built on httpx."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self

import httpx

from karu._internal.fakes import resolve_http_transport
from karu._internal.protocols import NoOpTracer
from karu.httpclient._helpers import (
    max_retries_for,
    prepare_request_kwargs,
    resolve_url,
    send_with_retry,
    stream_with_retry,
)
from karu.httpclient._pool import IDEMPOTENT_HTTP_METHODS, ClientPool
from karu.httpclient.response import HttpResponse
from karu.tracing.context import active_traceparent, active_tracer, extract_url_span_attrs

__all__ = ["DEFAULT_RETRY_STATUSES", "IDEMPOTENT_HTTP_METHODS", "Client", "JsonValue"]

type BodyFormat = Literal["json", "form", "multipart"]
type Attachment = tuple[str, tuple[str | None, bytes | str] | tuple[str | None, bytes | str, str]]
type JsonValue = dict[str, Any] | list[Any] | str | int | float | bool | None

DEFAULT_RETRY_STATUSES: tuple[int, ...] = (429, 500, 502, 503, 504)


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
    _keepalive: float = 5.0
    _max_response_bytes: int | None = None
    _retry_times: int = 0
    _retry_backoff: float = 0.05
    _retry_on: tuple[int, ...] = DEFAULT_RETRY_STATUSES
    _retry_non_idempotent: bool = False
    _follow_redirects: bool = False
    _transport: httpx.AsyncBaseTransport | None = None
    _client: httpx.AsyncClient | None = field(default=None, repr=False, compare=False)
    _pool: ClientPool = field(default_factory=ClientPool, repr=False, compare=False)

    def _clone(self, **changes: Any) -> Self:
        return replace(self, _client=None, **changes)

    def base_url(self, url: str) -> Self:
        return self._clone(_base_url=url)

    def with_url_parameters(self, **params: Any) -> Self:
        merged = dict(self._url_params)
        for key, value in params.items():
            merged[key] = str(value)
        return self._clone(_url_params=tuple(merged.items()))

    def with_headers(self, mapping: Mapping[str, str]) -> Self:
        merged = dict(self._headers)
        for key, value in mapping.items():
            merged[key] = str(value)
        return self._clone(_headers=tuple(merged.items()))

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

    def keepalive(self, seconds: float) -> Self:
        """Close connections idle for ``seconds``: set it below the server's own idle limit."""
        return self._clone(_keepalive=seconds)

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
        allow_non_idempotent: bool = False,
    ) -> Self:
        return self._clone(
            _retry_times=max(0, times),
            _retry_backoff=backoff,
            _retry_on=retry_on,
            _retry_non_idempotent=allow_non_idempotent,
        )

    def with_follow_redirects(self, flag: bool = True) -> Self:
        return self._clone(_follow_redirects=flag)

    def with_transport(self, transport: httpx.AsyncBaseTransport | None) -> Self:
        return self._clone(_transport=transport)

    def _build_client(self, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
        timeout_cfg = httpx.Timeout(self._timeout, connect=self._connect_timeout)
        return httpx.AsyncClient(
            timeout=timeout_cfg,
            limits=httpx.Limits(
                max_connections=100, max_keepalive_connections=20, keepalive_expiry=self._keepalive
            ),
            follow_redirects=self._follow_redirects,
            transport=transport,
        )

    def _acquire_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._transport is None and (transport := resolve_http_transport()) is not None:
            return self._build_client(transport), True
        if self._client is not None and not self._client.is_closed:
            return self._client, False
        client = self._build_client(self._transport)
        self._pool.track(client)
        object.__setattr__(self, "_client", client)
        return client, False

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

    async def send(self, method: str, url: str, **req_kwargs: Any) -> HttpResponse:
        target, kwargs = self._prepare(url, req_kwargs)
        upper = method.upper()
        max_retries = max_retries_for(upper, self._retry_times, self._retry_non_idempotent)
        client, ephemeral = self._acquire_client()
        tracer = active_tracer()
        try:
            span_cm: Any = (
                nullcontext(None)
                if isinstance(tracer, NoOpTracer)
                else tracer.start_span("http.client", extract_url_span_attrs(upper, target))
            )
            async with span_cm as span:
                self._inject_traceparent(kwargs)
                try:
                    resp = await send_with_retry(
                        client,
                        upper,
                        target,
                        kwargs,
                        max_retries=max_retries,
                        retry_backoff=self._retry_backoff,
                        retry_on=self._retry_on,
                        max_response_bytes=self._max_response_bytes,
                    )
                except BaseException as exc:
                    if span is not None:
                        span.record_exception(exc)
                    raise
                if span is not None:
                    span.set_attribute("http.response.status_code", resp.status)
                return resp
        finally:
            if ephemeral:
                await client.aclose()

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        url: str,
        **req_kwargs: Any,
    ) -> AsyncGenerator[HttpResponse]:
        target, kwargs = self._prepare(url, req_kwargs)
        upper = method.upper()
        max_retries = max_retries_for(upper, self._retry_times, self._retry_non_idempotent)
        client, ephemeral = self._acquire_client()
        tracer = active_tracer()
        try:
            span_cm: Any = (
                nullcontext(None)
                if isinstance(tracer, NoOpTracer)
                else tracer.start_span("http.client", extract_url_span_attrs(upper, target))
            )
            async with span_cm as span:
                self._inject_traceparent(kwargs)
                try:
                    async with stream_with_retry(
                        client,
                        upper,
                        target,
                        kwargs,
                        max_retries=max_retries,
                        retry_backoff=self._retry_backoff,
                        retry_on=self._retry_on,
                        max_response_bytes=self._max_response_bytes,
                    ) as resp:
                        if span is not None:
                            span.set_attribute("http.response.status_code", resp.status)
                        yield resp
                except BaseException as exc:
                    if span is not None:
                        span.record_exception(exc)
                    raise
        finally:
            if ephemeral:
                await client.aclose()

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
        object.__setattr__(self, "_client", None)
        await self._pool.close()
