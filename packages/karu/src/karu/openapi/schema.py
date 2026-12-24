"""JSON Schema 2020-12 / OpenAPI 3.1 schema extraction and $ref hoisting."""

from __future__ import annotations

import types
from collections.abc import Mapping
from dataclasses import MISSING, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Union, cast, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, TypeAdapter
from pydantic import SecretStr as PydanticSecretStr
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, JsonSchemaValue
from pydantic_core import core_schema

from karu._internal.json import SecretStr
from karu._internal.routepattern import PARAM_TYPE_PATTERNS
from karu.validation._typed import declared_fields, field_input_keys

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


def _redacted_schema_for_core(schema: Mapping[str, Any], error_info: str) -> JsonSchemaValue | None:
    cls = schema.get("cls")
    if cls is not None:
        redacted = _is_secret_or_redacted(cls)
        if redacted is not None:
            return redacted
    func_info = schema.get("function")
    if isinstance(func_info, dict):
        fn = func_info.get("function")
        qualname = str(getattr(fn, "__qualname__", "")).lower()
        if "secretstr" in qualname:
            return dict(_PASSWORD_SCHEMA)
        if "encrypted" in qualname or "hidden" in qualname:
            return dict(_WRITE_ONLY_STRING_SCHEMA)
    lower = error_info.lower()
    if "secretstr" in lower:
        return dict(_PASSWORD_SCHEMA)
    if "encrypted" in lower or "hidden" in lower:
        return dict(_WRITE_ONLY_STRING_SCHEMA)
    return None


class _KaruJsonSchemaGenerator(GenerateJsonSchema):
    """Fail-safe JSON Schema generator handling Karu SecretStr/Encrypted/Hidden types."""

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        try:
            return super().default_schema(schema)
        except Exception:
            return self.generate_inner(schema["schema"])

    def _get_alias_name(self, field: Any, name: str) -> str:
        # Karu's JSON encoder writes field names unless the model's config asks for aliases.
        if self.mode == "serialization" and not self._config.serialize_by_alias:
            return name
        return super()._get_alias_name(field, name)

    def handle_invalid_for_json_schema(self, schema: Any, error_info: str) -> JsonSchemaValue:
        redacted = _redacted_schema_for_core(cast(Mapping[str, Any], schema), error_info)
        if redacted is not None:
            return redacted
        return {}


def _is_secret_or_redacted(tp: Any) -> dict[str, Any] | None:
    origin = get_origin(tp) or tp
    if origin in (SecretStr, PydanticSecretStr):
        return dict(_PASSWORD_SCHEMA)
    if isinstance(origin, type) and (
        bool(getattr(origin, "__karu_refuse_json__", False))
        or bool(getattr(origin, "__karu_hidden__", False))
    ):
        return dict(_WRITE_ONLY_STRING_SCHEMA)
    return None


def _unwrap_annotation(tp: Any) -> Any:
    while get_origin(tp) is Annotated:
        tp = get_args(tp)[0]
    return tp


def is_schema_candidate(tp: Any) -> bool:
    """Return True if a type annotation represents a structured API payload/response."""
    if tp is None or tp is Any or tp is type(None):
        return False
    unwrapped = _unwrap_annotation(tp)
    if isinstance(unwrapped, type) and issubclass(unwrapped, BaseModel):
        return True
    origin = get_origin(unwrapped)
    if origin in (list, tuple, set, frozenset, dict):
        return True
    if origin in (Union, types.UnionType):
        return any(is_schema_candidate(arg) for arg in get_args(unwrapped))
    return False


def path_param_schema(
    param_name: str,
    param_type: str | None,
    handler_annotations: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Infer an OpenAPI 3.1 schema for a route path parameter."""
    if param_type and param_type in _PATH_TYPE_SCHEMAS:
        return dict(_PATH_TYPE_SCHEMAS[param_type])
    if handler_annotations and param_name in handler_annotations:
        ann = _unwrap_annotation(handler_annotations[param_name])
        if get_origin(ann) in (Union, types.UnionType):
            non_none = [arg for arg in get_args(ann) if arg is not type(None)]
            if len(non_none) == 1:
                ann = _unwrap_annotation(non_none[0])
        if ann is int:
            return {"type": "integer"}
        if ann is float or ann is Decimal:
            return {"type": "number"}
        if ann is bool:
            return {"type": "boolean"}
        if ann is UUID:
            return {"type": "string", "format": "uuid"}
        if ann is datetime:
            return {"type": "string", "format": "date-time"}
        if ann is date:
            return {"type": "string", "format": "date"}
    return {"type": "string"}


def _is_required(owner: Any, name: str) -> bool:
    """Return whether a model, dataclass or TypedDict needs a value for the field."""
    if (info := getattr(owner, "__pydantic_fields__", {}).get(name)) is not None:
        return info.is_required()
    if is_dataclass(owner):
        field = next(f for f in fields(owner) if f.name == name)
        return field.default is MISSING and field.default_factory is MISSING
    return name in getattr(owner, "__required_keys__", ())


class SchemaRegistry:
    """Collects the types in a document, then generates all their schemas in one pass.

    One pass lets Pydantic name the components, so models that share a name stay apart.
    """

    def __init__(self) -> None:
        self._pending: list[tuple[JsonSchemaMode, TypeAdapter[Any], dict[str, Any]]] = []

    def schema_for(self, tp: Any, mode: JsonSchemaMode = "validation") -> dict[str, Any]:
        """Return the schema of a type or raw schema dict; ``resolve()`` fills in the types.

        Use the ``serialization`` mode for responses, whose shape can differ from the input.
        """
        if isinstance(tp, Mapping):
            return dict(tp)
        if tp is None:
            return {"type": "null"}
        redacted = _is_secret_or_redacted(_unwrap_annotation(tp))
        if redacted is not None:
            return redacted
        try:
            adapter = TypeAdapter(tp)
            adapter.json_schema(mode=mode, schema_generator=_KaruJsonSchemaGenerator)
        except Exception:
            # Pydantic or the type's own schema hook can't describe it, so allow anything here
            # instead of losing the whole document in resolve().
            return {}
        schema: dict[str, Any] = {}
        self._pending.append((mode, adapter, schema))
        return schema

    def resolve(self) -> dict[str, dict[str, Any]]:
        """Fill in every schema handed out by ``schema_for`` and return the shared components."""
        inputs: list[tuple[int, JsonSchemaMode, TypeAdapter[Any]]] = [
            (index, mode, adapter) for index, (mode, adapter, _) in enumerate(self._pending)
        ]
        schemas, shared = TypeAdapter.json_schemas(
            inputs,
            ref_template="#/components/schemas/{model}",
            schema_generator=_KaruJsonSchemaGenerator,
        )
        for index, (mode, _, schema) in enumerate(self._pending):
            schema.update(schemas[index, mode])
        return dict(sorted(shared.get("$defs", {}).items()))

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
