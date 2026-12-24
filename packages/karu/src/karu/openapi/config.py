"""Configuration and route metadata dataclasses for Karu OpenAPI 3.1 support."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = ["OpenAPIConfig", "OpenAPIMeta", "merge_meta"]


@dataclass(frozen=True, slots=True)
class OpenAPIConfig:
    """Opt-in OpenAPI 3.1 document and interactive docs UI configuration."""

    title: str = ""
    version: str = "1.0.0"
    description: str = ""
    servers: Sequence[str | Mapping[str, Any]] = ()
    spec_path: str = "/openapi.json"
    swagger_path: str | None = "/docs"
    scalar_path: str | None = "/scalar"
    enabled: bool = True
    include_unannotated: bool = True
    security_schemes: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    tags: Sequence[Mapping[str, Any]] = ()

    def __post_init__(self) -> None:
        if self.enabled and not self.spec_path.strip():
            raise ValueError("OpenAPIConfig.spec_path must be non-empty when enabled=True.")


def configured_openapi(options: Any, config: Any) -> OpenAPIConfig:
    """Return ``Options.openapi``, else the ``OPENAPI_*`` settings, whether or not enabled."""
    if options.openapi is not None:
        return options.openapi
    env = config.openapi
    return OpenAPIConfig(
        title=env.title,
        version=env.version,
        spec_path=env.path,
        swagger_path=env.docs_path,
        scalar_path=env.scalar_path,
        enabled=env.enabled,
    )


@dataclass(frozen=True, slots=True)
class OpenAPIMeta:
    """Per-route or per-handler OpenAPI operation metadata."""

    summary: str | None = None
    description: str | None = None
    tags: tuple[str, ...] | None = None
    request_body: Any = None
    request_content_type: str | None = None
    response: Any = None
    response_status: int | None = None
    responses: Mapping[int | str, Any] | None = None
    query: Any = None
    deprecated: bool | None = None
    operation_id: str | None = None
    security: tuple[Mapping[str, tuple[str, ...]], ...] | None = None
    include_in_schema: bool | None = None


def normalize_security(
    security: Sequence[Mapping[str, Sequence[str]]] | None,
) -> tuple[Mapping[str, tuple[str, ...]], ...] | None:
    """Normalize security requirement mappings into immutable tuples."""
    if security is None:
        return None
    return tuple({str(k): tuple(str(s) for s in v) for k, v in item.items()} for item in security)


def build_meta(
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
) -> OpenAPIMeta:
    """Build an immutable OpenAPIMeta from user-supplied keyword arguments."""
    return OpenAPIMeta(
        summary=summary,
        description=description,
        tags=tuple(tags) if tags is not None else None,
        request_body=request_body,
        request_content_type=request_content_type,
        response=response,
        response_status=response_status,
        responses=dict(responses) if responses is not None else None,
        query=query,
        deprecated=deprecated,
        operation_id=operation_id,
        security=normalize_security(security),
        include_in_schema=include_in_schema,
    )


def merge_meta(base: OpenAPIMeta | None, override: OpenAPIMeta | None) -> OpenAPIMeta:
    """Merge two OpenAPIMeta instances where non-None fields in override take precedence."""
    if base is None:
        return override if override is not None else OpenAPIMeta()
    if override is None:
        return base
    merged_responses: dict[int | str, Any] | None = None
    if base.responses is not None or override.responses is not None:
        merged_responses = {}
        if base.responses is not None:
            merged_responses.update(base.responses)
        if override.responses is not None:
            merged_responses.update(override.responses)
    return OpenAPIMeta(
        summary=override.summary if override.summary is not None else base.summary,
        description=(
            override.description if override.description is not None else base.description
        ),
        tags=override.tags if override.tags is not None else base.tags,
        request_body=(
            override.request_body if override.request_body is not None else base.request_body
        ),
        request_content_type=(
            override.request_content_type
            if override.request_content_type is not None
            else base.request_content_type
        ),
        response=override.response if override.response is not None else base.response,
        response_status=(
            override.response_status
            if override.response_status is not None
            else base.response_status
        ),
        responses=merged_responses,
        query=override.query if override.query is not None else base.query,
        deprecated=override.deprecated if override.deprecated is not None else base.deprecated,
        operation_id=(
            override.operation_id if override.operation_id is not None else base.operation_id
        ),
        security=override.security if override.security is not None else base.security,
        include_in_schema=(
            override.include_in_schema
            if override.include_in_schema is not None
            else base.include_in_schema
        ),
    )
