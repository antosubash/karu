"""Immutable fluent async HTTP client built on httpx."""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self
from urllib.parse import quote

import httpx

from karu.httpclient._pool import IDEMPOTENT_HTTP_METHODS, ClientPool
from karu.httpclient.errors import HttpConnectionError
from karu.httpclient.response import HttpResponse

__all__ = ["DEFAULT_RETRY_STATUSES", "IDEMPOTENT_HTTP_METHODS", "Client"]

type BodyFormat = Literal["json", "form", "multipart"]
type Attachment = tuple[str, tuple[str | None, bytes | str] | tuple[str | None, bytes | str, str]]

_URL_PARAM_RE = re.compile(r"\{([^{}]+)\}")
DEFAULT_RETRY_STATUSES: tuple[int, ...] = (429, 500, 502, 503, 504)


def _active_http_fake() -> Any:
    mod = sys.modules.get("karu.testing.httpclient")
    if mod is None:
        return None
    return mod.current_http_fake()


@dataclass(frozen=True, slots=True)
class Client:
    """Immutable, fluent async HTTP client with safe defaults."""

    _base_url: str = ""
    _url_params: tuple[tuple[str, str], ...] = ()
    _headers: tuple[tuple[str, str], ...] = ()
    _auth: tuple[str, str] | None = None
    _body_format: BodyFormat = "json"
    _attachments: tuple[Attachment, ...] = ()
    _timeout: float = 30.0
    _connect_timeout: float = 10.0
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

    def with_follow_redirects(self, flag: bool = False) -> Self:
        return self._clone(_follow_redirects=flag)

    def with_transport(self, transport: httpx.AsyncBaseTransport | None) -> Self:
        return self._clone(_transport=transport)

    def _resolve_url(self, url: str) -> str:
        params = dict(self._url_params)
        if params:
            url = _URL_PARAM_RE.sub(
                lambda m: (
                    quote(params[m.group(1)], safe="") if m.group(1) in params else m.group(0)
                ),
                url,
            )
        if url.startswith(("http://", "https://")) or not self._base_url:
            return url
        return f"{self._base_url.rstrip('/')}/{url.lstrip('/')}"

    def _build_client(self, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
        timeout_cfg = httpx.Timeout(self._timeout, connect=self._connect_timeout)
        return httpx.AsyncClient(
            timeout=timeout_cfg,
            follow_redirects=self._follow_redirects,
            transport=transport,
        )

    def _acquire_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._transport is None:
            fake = _active_http_fake()
            if fake is not None:
                return self._build_client(fake.transport()), True
        if self._client is not None and not self._client.is_closed:
            return self._client, False
        client = self._build_client(self._transport)
        self._pool.track(client)
        object.__setattr__(self, "_client", client)
        return client, False

    def _prepare_request_kwargs(
        self,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        data: Any = None,
        content: bytes | str | None = None,
        files: Any = None,
    ) -> dict[str, Any]:
        req_headers = dict(self._headers)
        if headers:
            req_headers.update(headers)
        kwargs: dict[str, Any] = {}
        if req_headers:
            kwargs["headers"] = req_headers
        if params is not None:
            kwargs["params"] = params
        if self._auth is not None:
            kwargs["auth"] = httpx.BasicAuth(*self._auth)
        if content is not None:
            kwargs["content"] = content
        if json is not None:
            kwargs["json"] = json
        elif data is not None:
            if self._body_format == "json" and isinstance(data, Mapping):
                kwargs["json"] = data
            else:
                kwargs["data"] = data
        if files is not None:
            kwargs["files"] = files
        elif self._attachments:
            kwargs["files"] = list(self._attachments)
        return kwargs

    def _prepare(self, url: str, kwargs: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        target = self._resolve_url(url)
        return target, self._prepare_request_kwargs(**kwargs)

    async def send(self, method: str, url: str, **req_kwargs: Any) -> HttpResponse:
        target, kwargs = self._prepare(url, req_kwargs)
        upper = method.upper()
        max_retries = (
            self._retry_times
            if self._retry_non_idempotent or upper in IDEMPOTENT_HTTP_METHODS
            else 0
        )
        client, ephemeral = self._acquire_client()
        try:
            for attempt in range(max_retries + 1):
                try:
                    raw = await client.request(upper, target, **kwargs)
                except httpx.TransportError as exc:
                    if attempt < max_retries:
                        await asyncio.sleep(self._retry_backoff * (2**attempt))
                        continue
                    raise HttpConnectionError(str(exc)) from exc
                if raw.status_code in self._retry_on and attempt < max_retries:
                    await asyncio.sleep(self._retry_backoff * (2**attempt))
                    continue
                return HttpResponse(raw)
        finally:
            if ephemeral:
                await client.aclose()
        raise HttpConnectionError("HTTP request failed without a response.")

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        url: str,
        **req_kwargs: Any,
    ) -> AsyncGenerator[HttpResponse]:
        target, kwargs = self._prepare(url, req_kwargs)
        client, ephemeral = self._acquire_client()
        try:
            try:
                async with client.stream(method.upper(), target, **kwargs) as raw:
                    yield HttpResponse(raw)
            except httpx.TransportError as exc:
                raise HttpConnectionError(str(exc)) from exc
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

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.get(url, **kwargs)).ensure_successful().json()

    async def post_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.post(url, **kwargs)).ensure_successful().json()

    async def put_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.put(url, **kwargs)).ensure_successful().json()

    async def patch_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.patch(url, **kwargs)).ensure_successful().json()

    async def delete_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.delete(url, **kwargs)).ensure_successful().json()

    async def close(self) -> None:
        object.__setattr__(self, "_client", None)
        await self._pool.close()
