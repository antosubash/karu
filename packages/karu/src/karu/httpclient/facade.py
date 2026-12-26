"""Top-level convenience functions for ``karu.httpclient``."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from karu.httpclient._public_only import IPNetwork
from karu.httpclient.client import DEFAULT_RETRY_STATUSES, Client, JsonValue
from karu.httpclient.response import HttpResponse

__all__ = [
    "accept_json",
    "as_form",
    "as_json",
    "as_multipart",
    "attach",
    "base_url",
    "connect_timeout",
    "delete",
    "delete_json",
    "get",
    "get_json",
    "head",
    "options",
    "patch",
    "patch_json",
    "post",
    "post_json",
    "public_only",
    "put",
    "put_json",
    "retry",
    "send",
    "stream",
    "timeout",
    "with_basic_auth",
    "with_follow_redirects",
    "with_header",
    "with_headers",
    "with_token",
    "with_transport",
    "with_url_parameters",
]


def base_url(url: str) -> Client:
    return Client().base_url(url)


def with_url_parameters(**params: Any) -> Client:
    return Client().with_url_parameters(**params)


def with_headers(mapping: Mapping[str, str]) -> Client:
    return Client().with_headers(mapping)


def with_header(key: str, value: str) -> Client:
    return Client().with_header(key, value)


def accept_json() -> Client:
    return Client().accept_json()


def with_token(token: str, scheme: str = "Bearer") -> Client:
    return Client().with_token(token, scheme=scheme)


def with_basic_auth(username: str, password: str) -> Client:
    return Client().with_basic_auth(username, password)


def as_form() -> Client:
    return Client().as_form()


def as_json() -> Client:
    return Client().as_json()


def as_multipart() -> Client:
    return Client().as_multipart()


def attach(
    name: str,
    content: bytes | str,
    filename: str | None = None,
    content_type: str | None = None,
) -> Client:
    return Client().attach(name, content, filename=filename, content_type=content_type)


def timeout(seconds: float) -> Client:
    return Client().timeout(seconds)


def connect_timeout(seconds: float) -> Client:
    return Client().connect_timeout(seconds)


def retry(
    times: int,
    *,
    backoff: float = 0.05,
    retry_on: tuple[int, ...] = DEFAULT_RETRY_STATUSES,
    allow_non_idempotent: bool | None = None,
) -> Client:
    return Client().retry(
        times,
        backoff=backoff,
        retry_on=retry_on,
        allow_non_idempotent=allow_non_idempotent,
    )


def public_only(*, allow: Iterable[str | IPNetwork] = (), hide_urls: bool = False) -> Client:
    return Client().public_only(allow=allow, hide_urls=hide_urls)


def with_follow_redirects(flag: bool = True) -> Client:
    return Client().with_follow_redirects(flag)


def with_transport(transport: httpx2.AsyncBaseTransport | None) -> Client:
    return Client().with_transport(transport)


async def send(method: str, url: str, **kwargs: Any) -> HttpResponse:
    client = Client()
    try:
        return await client.send(method, url, **kwargs)
    finally:
        await client.close()


async def get(url: str, **kwargs: Any) -> HttpResponse:
    return await send("GET", url, **kwargs)


async def post(url: str, **kwargs: Any) -> HttpResponse:
    return await send("POST", url, **kwargs)


async def put(url: str, **kwargs: Any) -> HttpResponse:
    return await send("PUT", url, **kwargs)


async def patch(url: str, **kwargs: Any) -> HttpResponse:
    return await send("PATCH", url, **kwargs)


async def delete(url: str, **kwargs: Any) -> HttpResponse:
    return await send("DELETE", url, **kwargs)


async def head(url: str, **kwargs: Any) -> HttpResponse:
    return await send("HEAD", url, **kwargs)


async def options(url: str, **kwargs: Any) -> HttpResponse:
    return await send("OPTIONS", url, **kwargs)


async def get_json(url: str, **kwargs: Any) -> JsonValue:
    async with Client() as client:
        return await client.get_json(url, **kwargs)


async def post_json(url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
    async with Client() as client:
        return await client.post_json(url, payload, **kwargs)


async def put_json(url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
    async with Client() as client:
        return await client.put_json(url, payload, **kwargs)


async def patch_json(url: str, payload: Any = None, **kwargs: Any) -> JsonValue:
    async with Client() as client:
        return await client.patch_json(url, payload, **kwargs)


async def delete_json(url: str, **kwargs: Any) -> JsonValue:
    async with Client() as client:
        return await client.delete_json(url, **kwargs)


@asynccontextmanager
async def stream(method: str, url: str, **kwargs: Any) -> AsyncGenerator[HttpResponse]:
    client = Client()
    try:
        async with client.stream(method, url, **kwargs) as resp:
            yield resp
    finally:
        await client.close()
