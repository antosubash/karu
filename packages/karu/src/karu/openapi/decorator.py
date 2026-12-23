"""Declarative @openapi(...) decorator for Karu route handlers."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from karu.openapi.config import OpenAPIMeta, build_meta, merge_meta

__all__ = ["get_handler_openapi", "openapi"]

_OPENAPI_META_ATTR = "__karu_openapi__"


def openapi(
    *,
    summary: str | None = None,
    description: str | None = None,
    tags: Sequence[str] | None = None,
    request_body: Any = None,
    request_content_type: str | None = None,
    response: Any = None,
    response_status: int | None = None,
    responses: Mapping[int | str, Any] | None = None,
    query: Any = None,
    deprecated: bool | None = None,
    operation_id: str | None = None,
    security: Sequence[Mapping[str, Sequence[str]]] | None = None,
    include_in_schema: bool | None = None,
) -> Callable[[Any], Any]:
    """Attach OpenAPI operation metadata to a route handler without wrapping its signature."""
    meta = build_meta(
        summary=summary,
        description=description,
        tags=tags,
        request_body=request_body,
        request_content_type=request_content_type,
        response=response,
        response_status=response_status,
        responses=responses,
        query=query,
        deprecated=deprecated,
        operation_id=operation_id,
        security=security,
        include_in_schema=include_in_schema,
    )

    def _decorator[F: Callable[..., Any]](fn: F) -> F:
        existing = getattr(fn, _OPENAPI_META_ATTR, None)
        merged = merge_meta(existing if isinstance(existing, OpenAPIMeta) else None, meta)
        setattr(fn, _OPENAPI_META_ATTR, merged)
        return fn

    return _decorator


def get_handler_openapi(handler: Any) -> OpenAPIMeta | None:
    """Read attached OpenAPIMeta from a handler or its unwrapped target."""
    direct = getattr(handler, _OPENAPI_META_ATTR, None)
    if isinstance(direct, OpenAPIMeta):
        return direct
    try:
        unwrapped = inspect.unwrap(handler)
    except Exception:
        return None
    found = getattr(unwrapped, _OPENAPI_META_ATTR, None)
    return found if isinstance(found, OpenAPIMeta) else None
