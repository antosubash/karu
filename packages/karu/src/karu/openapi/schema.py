"""JSON Schema 2020-12 / OpenAPI 3.1 schema extraction and $ref hoisting."""

from __future__ import annotations

import contextlib
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import MISSING, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_origin
from uuid import UUID

from pydantic import BaseModel, TypeAdapter
from pydantic import SecretStr as PydanticSecretStr
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, JsonSchemaValue

from karu._internal.annotations import (
    declared_fields,
    field_input_keys,
    union_choices,
    unwrap,
)
from karu._internal.json import SecretStr, is_secret_type
from karu._internal.routepattern import PARAM_TYPE_PATTERNS
from karu.validation._typed import adapter_for

__all__ = ["SchemaRegistry", "is_schema_candidate", "path_param_schema"]

_PASSWORD_SCHEMA: dict[str, Any] = {"type": "string", "format": "password", "writeOnly": True}
_WRITE_ONLY_STRING_SCHEMA: dict[str, Any] = {"type": "string", "writeOnly": True}

_PATH_TYPE_SCHEMAS: dict[str, dict[str, Any]] = {
    "int": {"type": "integer"},
    "float": {"type": "number"},
    "bool": {"type": "boolean"},
    "uuid": {"type": "string", "format": "uuid"},
    "str": {"type": "string"},
    "alpha": {"type": "string", "pattern": PARAM_TYPE_PATTERNS["alpha"].pattern},
    "slug": {"type": "string", "pattern": PARAM_TYPE_PATTERNS["slug"].pattern},
}


_ANNOTATION_SCHEMAS: dict[Any, dict[str, Any]] = {
    int: _PATH_TYPE_SCHEMAS["int"],
    float: _PATH_TYPE_SCHEMAS["float"],
    Decimal: _PATH_TYPE_SCHEMAS["float"],
    bool: _PATH_TYPE_SCHEMAS["bool"],
    UUID: _PATH_TYPE_SCHEMAS["uuid"],
    datetime: {"type": "string", "format": "date-time"},
    date: {"type": "string", "format": "date"},
}


class _KaruJsonSchemaGenerator(GenerateJsonSchema):
    """Fail-safe JSON Schema generator handling Karu SecretStr/Encrypted/Hidden types."""

    def _get_alias_name(self, field: Any, name: str) -> str:
        # Karu's JSON encoder writes field names unless the model's config asks for aliases.
        if self.mode == "serialization" and not self._config.serialize_by_alias:
            return name
        return super()._get_alias_name(field, name)

    def handle_invalid_for_json_schema(self, schema: Any, error_info: str) -> JsonSchemaValue:
        return _redacted_schema(schema.get("cls")) or {}


def _redacted_schema(tp: Any) -> dict[str, Any] | None:
    """Return the schema that stands for a secret type, or None for any other type."""
    origin = get_origin(tp) or tp
    if origin in (SecretStr, PydanticSecretStr):
        return dict(_PASSWORD_SCHEMA)
    return dict(_WRITE_ONLY_STRING_SCHEMA) if is_secret_type(origin) else None


def is_schema_candidate(tp: Any) -> bool:
    """Return True if a type annotation represents a structured API payload/response."""
    tp = unwrap(tp)
    if choices := union_choices(tp):
        return any(is_schema_candidate(choice) for choice in choices)
    if (get_origin(tp) or tp) in (list, tuple, set, frozenset, dict):
        return get_origin(tp) is not None
    return bool(declared_fields(tp)) or (isinstance(tp, type) and issubclass(tp, BaseModel))


def path_param_schema(
    param_name: str,
    param_type: str | None,
    handler_annotations: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Infer an OpenAPI 3.1 schema for a route path parameter."""
    if param_type and param_type in _PATH_TYPE_SCHEMAS:
        return dict(_PATH_TYPE_SCHEMAS[param_type])
    annotation = unwrap((handler_annotations or {}).get(param_name))
    return dict(_ANNOTATION_SCHEMAS.get(annotation, _PATH_TYPE_SCHEMAS["str"]))


def _is_required(owner: Any, name: str) -> bool:
    """Return whether a model, dataclass or TypedDict needs a value for the field."""
    if (info := getattr(owner, "__pydantic_fields__", {}).get(name)) is not None:
        return info.is_required()
    if is_dataclass(owner):
        field = next(f for f in fields(owner) if f.name == name)
        return field.default is MISSING and field.default_factory is MISSING
    return name in getattr(owner, "__required_keys__", ())


type _Pending = tuple[JsonSchemaMode, TypeAdapter[Any], dict[str, Any]]


def _generate(pending: Sequence[_Pending]) -> tuple[list[JsonSchemaValue], dict[str, Any]]:
    """Return one schema per entry, and the components they share."""
    schemas, shared = TypeAdapter.json_schemas(
        [(index, mode, adapter) for index, (mode, adapter, _) in enumerate(pending)],
        ref_template="#/components/schemas/{model}",
        schema_generator=_KaruJsonSchemaGenerator,
    )
    ordered = [schemas[index, mode] for index, (mode, _, _) in enumerate(pending)]
    return ordered, dict(sorted(shared.get("$defs", {}).items()))


def _can_generate(entry: _Pending) -> bool:
    try:
        _generate([entry])
    except Exception:
        return False
    return True


class SchemaRegistry:
    """Collects the types in a document, then generates all their schemas in one pass.

    One pass lets Pydantic name the components, so models that share a name stay apart.
    """

    def __init__(self) -> None:
        self._pending: list[_Pending] = []
        self._known: dict[Hashable, dict[str, Any]] = {}

    def schema_for(self, tp: Any, mode: JsonSchemaMode = "validation") -> dict[str, Any]:
        """Return the schema of a type or raw schema dict; ``resolve()`` fills in the types.

        Use the ``serialization`` mode for responses, whose shape can differ from the input.
        """
        if isinstance(tp, Mapping):
            return dict(tp)
        if tp is None:
            return {"type": "null"}
        redacted = _redacted_schema(unwrap(tp))
        if redacted is not None:
            return redacted
        schema: dict[str, Any] = {}
        with contextlib.suppress(TypeError):  # unhashable annotation metadata
            if (known := self._known.setdefault((mode, tp), schema)) is not schema:
                return known
        # A type that Pydantic can't describe keeps the empty schema, which allows anything.
        with contextlib.suppress(Exception):
            self._pending.append((mode, adapter_for(tp), schema))
        return schema

    def resolve(self) -> dict[str, dict[str, Any]]:
        """Fill in every schema handed out by ``schema_for`` and return the shared components."""
        try:
            schemas, components = _generate(self._pending)
        except Exception:  # one type's own schema hook failed, so leave out the types that do
            self._pending = [entry for entry in self._pending if _can_generate(entry)]
            schemas, components = _generate(self._pending)
        for (_, _, schema), generated in zip(self._pending, schemas, strict=True):
            schema.update(generated)
        return components

    def query_parameters_for(self, query_spec: Any) -> list[dict[str, Any]]:
        """Build OpenAPI query parameter objects from a BaseModel or {name: type} mapping."""
        if query_spec is None:
            return []
        params: list[dict[str, Any]] = []
        infos = getattr(query_spec, "__pydantic_fields__", {})
        for field_name, annotation in declared_fields(query_spec).items():
            info = infos.get(field_name)
            # A nested alias path has no query-string form, so the field's own name stands in.
            keys = (key for key in field_input_keys(query_spec, field_name) if len(key) == 1)
            param: dict[str, Any] = {
                "name": str(next(keys, (field_name,))[0]),
                "in": "query",
                "required": _is_required(query_spec, field_name),
                "schema": self.schema_for(annotation),
            }
            if info is not None and info.description:
                param["description"] = info.description
            params.append(param)
        if isinstance(query_spec, Mapping):
            for name, spec in query_spec.items():
                params.append(
                    {
                        "name": str(name),
                        "in": "query",
                        "required": False,
                        "schema": self.schema_for(spec),
                    }
                )
        return params
