"""The responses of an OpenAPI operation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, TypedDict

from karu.openapi.config import BODILESS_STATUSES, OpenAPIMeta
from karu.openapi.schema import SchemaRegistry
from karu.web.response import status_phrase

__all__ = ["build_responses"]

_RESPONSE_KEYS = frozenset({"description", "content", "headers", "$ref"})


class ErrorResponse(TypedDict):
    """The JSON that Karu answers an error with."""

    message: str


class ValidationErrorResponse(TypedDict):
    """The JSON that Karu answers invalid input with."""

    message: str
    errors: dict[str, list[str]]


def _describe(code: str, model: Any, registry: SchemaRegistry) -> dict[str, Any]:
    out: dict[str, Any] = {
        "description": status_phrase(int(code)) if code.isdigit() else "Response"
    }
    if model is not None:
        schema = registry.schema_for(model, "serialization")
        out["content"] = {"application/json": {"schema": schema}}
    return out


def _describe_error(code: str, registry: SchemaRegistry, *, known_shape: bool) -> dict[str, Any]:
    model = ValidationErrorResponse if code == "422" else ErrorResponse
    return _describe(code, model if known_shape else None, registry)


def build_responses(
    meta: OpenAPIMeta,
    inferred_return: Any,
    returned: Collection[int],
    unknown_return: bool,
    errors: Collection[int],
    registry: SchemaRegistry,
    *,
    known_error_shape: bool,
) -> dict[str, dict[str, Any]]:
    """Describe the declared responses, then the ones that the route is known to give.

    ``known_error_shape`` is False when the app renders its own errors.
    """
    responses: dict[str, dict[str, Any]] = {}
    for raw_code, spec in (meta.responses or {}).items():
        code = str(raw_code)
        if isinstance(spec, Mapping) and not _RESPONSE_KEYS.isdisjoint(spec):
            responses[code] = {**_describe(code, None, registry), **spec}
        elif spec is None and code.startswith(("4", "5")):
            responses[code] = _describe_error(code, registry, known_shape=known_error_shape)
        else:
            responses[code] = _describe(code, spec, registry)

    model = meta.response if meta.response is not None else inferred_return
    success: set[int] = set()
    if meta.response_status is not None:
        success = {meta.response_status}
    elif model is not None or not any(code.startswith("2") for code in responses):
        success = set(returned)
        if success and unknown_return:
            success.add(200)
    # A declared model needs a response that can have a body.
    carried = any(200 <= code < 300 and code not in BODILESS_STATUSES for code in success)
    if model is not None and meta.response_status is None and not carried:
        success.add(200)

    for status in success:
        code = str(status)
        if code not in responses:
            has_body = 200 <= status < 300 and status not in BODILESS_STATUSES
            if meta.response_status is not None:
                has_body = status not in BODILESS_STATUSES
            responses[code] = _describe(code, model if has_body else None, registry)

    if not any(code[0] in "23" for code in responses):
        responses["200"] = {"description": "Successful Response"}

    for status in errors:
        code = str(status)
        if code not in responses:
            responses[code] = _describe_error(code, registry, known_shape=known_error_shape)
    return dict(sorted(responses.items()))
