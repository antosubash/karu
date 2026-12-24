"""Shared HTTP validation, filter formatting, and request helpers for external search engines."""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from karu._internal.outbound import outbound_http_client
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.search.types import SearchError

__all__ = [
    "_escape_typesense_str",
    "_format_meili_filter",
    "_format_typesense_filter",
    "_http_json",
    "_http_request",
    "_parse_json_response",
    "_validate_filter_field",
    "_validate_http_index",
]

_FILTER_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _validate_filter_field(key: str) -> str:
    if not isinstance(key, str) or not _FILTER_FIELD_RE.fullmatch(key):
        raise ValueError(f"Invalid search filter field name: {key!r}.")
    return key


def _validate_http_index(index: str) -> str:
    if not isinstance(index, str):
        raise ValueError(f"Invalid search index name: {index!r}.")
    cleaned = index.strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or "/" in cleaned
        or "\\" in cleaned
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned)
    ):
        raise ValueError(f"Invalid search index name for HTTP endpoint: {index!r}.")
    return quote(cleaned, safe="")


def _parse_json_response(response: Any, *, provider: str) -> Any:
    if response.status < 200 or response.status >= 300:
        raise SearchError(f"{provider} request failed with HTTP {response.status}.")
    if not response.body.strip():
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise SearchError(f"{provider} returned invalid JSON.") from exc


def _escape_typesense_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace("`", "\\`")


def _format_meili_filter(filters: Mapping[str, Any]) -> list[str]:
    clauses: list[str] = []
    for key, val in filters.items():
        field_name = _validate_filter_field(key)
        if isinstance(val, bool):
            clauses.append(f"{field_name} = {'true' if val else 'false'}")
        elif isinstance(val, (int, float, Decimal)):
            if not math.isfinite(val):
                raise ValueError(f"Search filter value for {field_name!r} must be finite.")
            clauses.append(f"{field_name} = {val}")
        else:
            escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
            clauses.append(f'{field_name} = "{escaped}"')
    return clauses


def _format_typesense_filter(filters: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key, val in filters.items():
        field_name = _validate_filter_field(key)
        if isinstance(val, bool):
            parts.append(f"{field_name}:={'true' if val else 'false'}")
        elif isinstance(val, (int, float, Decimal)):
            if not math.isfinite(val):
                raise ValueError(f"Search filter value for {field_name!r} must be finite.")
            parts.append(f"{field_name}:={val}")
        else:
            parts.append(f"{field_name}:=`{_escape_typesense_str(str(val))}`")
    return " && ".join(parts)


async def _http_request(
    http_client: Client | None,
    *,
    timeout: float,
    configure: Callable[[Client], Client],
    action: str,
    send: Callable[[Client], Awaitable[Any]],
) -> Any:
    async with outbound_http_client(http_client, timeout=timeout) as base:
        try:
            return await send(configure(base))
        except (HttpClientError, HttpConnectionError) as exc:
            raise SearchError(f"{action} failed: {exc}") from exc


async def _http_json(
    http_client: Client | None,
    *,
    timeout: float,
    configure: Callable[[Client], Client],
    provider: str,
    action: str,
    send: Callable[[Client], Awaitable[Any]],
) -> Any:
    response = await _http_request(
        http_client,
        timeout=timeout,
        configure=configure,
        action=f"{provider} {action}",
        send=send,
    )
    return _parse_json_response(response, provider=provider)
