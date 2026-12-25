"""Configuration and route metadata dataclasses for Karu OpenAPI 3.1 support."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import Any

__all__ = ["BODILESS_STATUSES", "OpenAPIConfig", "OpenAPIMeta", "merge_meta"]

#: Statuses whose response never has a body.
BODILESS_STATUSES = frozenset({204, 205, 304})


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

    def __post_init__(self) -> None:
        if self.response is not None and self.response_status in BODILESS_STATUSES:
            raise ValueError(
                f"A {self.response_status} response has no body: remove response= or give it "
                "another response_status=."
            )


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
    if base is None or override is None:
        return base or override or OpenAPIMeta()
    values = ((spec.name, getattr(override, spec.name)) for spec in fields(OpenAPIMeta))
    changes = {name: value for name, value in values if value is not None}
    if base.responses is not None and override.responses is not None:
        changes["responses"] = {**base.responses, **override.responses}
    return replace(base, **changes)
