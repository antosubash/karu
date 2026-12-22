"""JSON Schema 2020-12 / OpenAPI 3.1 schema extraction and $ref hoisting."""

from __future__ import annotations

import types
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Union, cast, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, TypeAdapter
from pydantic import SecretStr as PydanticSecretStr
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from karu._internal.json import SecretStr, Sometimes
from karu._internal.routepattern import PARAM_TYPE_PATTERNS

__all__ = ["SchemaRegistry", "is_schema_candidate", "path_param_schema"]

_REF_PREFIX = "#/components/schemas/"
_DEFS_PREFIX = "#/$defs/"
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
    """Fail-safe JSON Schema generator handling Karu SecretStr/Sometimes/Encrypted/Hidden types."""

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        default = schema.get("default")
        if isinstance(default, Sometimes):
            if not default.is_set:
                return self.generate_inner(schema["schema"])
            updated = dict(schema)
            updated["default"] = default.value
            return super().default_schema(cast(core_schema.WithDefaultSchema, updated))
        try:
            return super().default_schema(schema)
        except Exception:
            return self.generate_inner(schema["schema"])

    def union_schema(self, schema: core_schema.UnionSchema) -> JsonSchemaValue:
        choices = schema.get("choices")
        if isinstance(choices, list) and len(choices) == 2:
            first = choices[0][0] if isinstance(choices[0], tuple) else choices[0]
            if (
                isinstance(first, dict)
                and first.get("type") == "is-instance"
                and first.get("cls") is Sometimes
            ):
                second = choices[1][0] if isinstance(choices[1], tuple) else choices[1]
                return self.generate_inner(second)
        return super().union_schema(schema)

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


def _unwrap_sometimes(tp: Any) -> Any:
    while get_origin(tp) is Sometimes:
        args = get_args(tp)
        tp = args[0] if args else Any
    return tp


def _unwrap_annotation(tp: Any) -> Any:
    while True:
        origin = get_origin(tp)
        if origin is Annotated:
            tp = get_args(tp)[0]
        elif origin is Sometimes:
            args = get_args(tp)
            tp = args[0] if args else Any
        else:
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


def _rewrite_refs(node: Any, renames: Mapping[str, str]) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                if value.startswith(_DEFS_PREFIX):
                    name = value[len(_DEFS_PREFIX) :]
                    out[key] = f"{_REF_PREFIX}{renames.get(name, name)}"
                elif value.startswith(_REF_PREFIX):
                    name = value[len(_REF_PREFIX) :]
                    out[key] = f"{_REF_PREFIX}{renames.get(name, name)}"
                else:
                    out[key] = value
            else:
                out[key] = _rewrite_refs(value, renames)
        return out
    if isinstance(node, list):
        return [_rewrite_refs(item, renames) for item in node]
    return node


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


class SchemaRegistry:
    """Per-document OpenAPI 3.1 schema collector with deterministic $ref hoisting."""

    def __init__(self) -> None:
        self._schemas: dict[str, dict[str, Any]] = {}
        self._model_names: dict[type[BaseModel], str] = {}

    @property
    def schemas(self) -> dict[str, dict[str, Any]]:
        return {name: self._schemas[name] for name in sorted(self._schemas)}

    def _register_schema(self, preferred_name: str, schema: dict[str, Any]) -> str:
        name = self._pick_name(preferred_name, schema, self._schemas)
        self._schemas[name] = schema
        return name

    def _pick_name(
        self,
        preferred_name: str,
        schema: dict[str, Any],
        reserved: Mapping[str, dict[str, Any]],
        *,
        raw_def: dict[str, Any] | None = None,
        local_names: Mapping[str, str] | None = None,
    ) -> str:
        def _matches(candidate: str, existing: dict[str, Any]) -> bool:
            if existing == schema:
                return True
            if raw_def is not None and local_names is not None:
                return existing == _rewrite_refs(
                    raw_def, {**local_names, preferred_name: candidate}
                )
            return False

        existing = reserved.get(preferred_name)
        if existing is None or _matches(preferred_name, existing):
            return preferred_name
        idx = 2
        while True:
            candidate = f"{preferred_name}_{idx}"
            current = reserved.get(candidate)
            if current is None or _matches(candidate, current):
                return candidate
            idx += 1

    def _match_existing_group(
        self,
        pending: list[tuple[str, dict[str, Any]]],
    ) -> dict[str, str] | None:
        """Check whether all defs in a batch match an existing suffix group in self._schemas."""
        suffixes: set[str] = {""}
        for def_name, _ in pending:
            prefix = f"{def_name}_"
            for existing_name in self._schemas:
                if existing_name.startswith(prefix) and existing_name[len(prefix) :].isdigit():
                    suffixes.add(existing_name[len(def_name) :])
        for suffix in sorted(suffixes):
            mapping = {def_name: f"{def_name}{suffix}" for def_name, _ in pending}
            if all(
                mapping[def_name] in self._schemas
                and self._schemas[mapping[def_name]] == _rewrite_refs(def_schema, mapping)
                for def_name, def_schema in pending
            ):
                return mapping
        return None

    def _hoist_defs(self, raw_schema: dict[str, Any]) -> dict[str, Any]:
        defs = raw_schema.pop("$defs", None)
        renames: dict[str, str] = {}
        if isinstance(defs, dict):
            pending = [
                (def_name, def_schema)
                for def_name in sorted(defs)
                if isinstance((def_schema := defs[def_name]), dict)
            ]
            matched_group = self._match_existing_group(pending)
            if matched_group is not None:
                renames = {k: v for k, v in matched_group.items() if k != v}
                return _rewrite_refs(raw_schema, renames)
            local_names: dict[str, str] = {name: name for name, _ in pending}
            resolved_schemas: dict[str, dict[str, Any]] = {}
            for _ in range(len(pending) + 1):
                changed = False
                batch_claims: dict[str, dict[str, Any]] = dict(self._schemas)
                resolved_schemas = {}
                for def_name, def_schema in pending:
                    rewritten = _rewrite_refs(def_schema, local_names)
                    picked = self._pick_name(
                        def_name,
                        rewritten,
                        batch_claims,
                        raw_def=def_schema,
                        local_names=local_names,
                    )
                    if picked != local_names[def_name]:
                        rewritten = _rewrite_refs(def_schema, {**local_names, def_name: picked})
                        local_names[def_name] = picked
                        changed = True
                    batch_claims[picked] = rewritten
                    resolved_schemas[def_name] = rewritten
                if not changed:
                    break
            for def_name, _ in pending:
                target = local_names[def_name]
                if target not in self._schemas:
                    self._schemas[target] = resolved_schemas[def_name]
                if target != def_name:
                    renames[def_name] = target
        return _rewrite_refs(raw_schema, renames)

    def _schema_for_model(self, model: type[BaseModel]) -> dict[str, Any]:
        cached_name = self._model_names.get(model)
        if cached_name is not None:
            return {"$ref": f"{_REF_PREFIX}{cached_name}"}
        try:
            raw = model.model_json_schema(
                ref_template=f"{_REF_PREFIX}{{model}}",
                schema_generator=_KaruJsonSchemaGenerator,
            )
        except Exception:
            raw = {"title": model.__name__, "type": "object"}
        cleaned = self._hoist_defs(dict(raw))
        if (
            len(cleaned) == 1
            and isinstance(cleaned.get("$ref"), str)
            and cleaned["$ref"].startswith(_REF_PREFIX)
        ):
            target = cleaned["$ref"][len(_REF_PREFIX) :]
            if target in self._schemas:
                self._model_names[model] = target
                return cleaned
        name = self._register_schema(model.__name__, cleaned)
        self._model_names[model] = name
        return {"$ref": f"{_REF_PREFIX}{name}"}

    def schema_for(self, tp: Any) -> dict[str, Any]:
        """Convert a Python/Pydantic type or raw schema dict into an OpenAPI 3.1 schema."""
        if isinstance(tp, Mapping):
            return dict(tp)
        if tp is None or tp is type(None):
            return {"type": "null"}
        if tp is Any:
            return {}
        preserved = _unwrap_sometimes(tp)
        unwrapped = _unwrap_annotation(preserved)
        redacted = _is_secret_or_redacted(unwrapped)
        if redacted is not None:
            return redacted
        if isinstance(unwrapped, type) and issubclass(unwrapped, BaseModel):
            return self._schema_for_model(unwrapped)
        if get_origin(preserved) is not Annotated:
            origin = get_origin(unwrapped)
            if origin is list:
                args = get_args(unwrapped)
                item_schema = self.schema_for(args[0]) if args else {}
                return {"type": "array", "items": item_schema}
            if origin is dict:
                args = get_args(unwrapped)
                val_schema = self.schema_for(args[1]) if len(args) == 2 else {}
                return {"type": "object", "additionalProperties": val_schema}
        try:
            adapter = TypeAdapter(preserved)
            raw = adapter.json_schema(
                ref_template=f"{_REF_PREFIX}{{model}}",
                schema_generator=_KaruJsonSchemaGenerator,
            )
            return self._hoist_defs(dict(raw))
        except Exception:
            return {}

    def query_parameters_for(self, query_spec: Any) -> list[dict[str, Any]]:
        """Build OpenAPI query parameter objects from a BaseModel or {name: type} mapping."""
        if query_spec is None:
            return []
        params: list[dict[str, Any]] = []
        if isinstance(query_spec, type) and issubclass(query_spec, BaseModel):
            for field_name, info in query_spec.model_fields.items():
                param_name = info.alias or field_name
                field_type: Any = (
                    Annotated[(info.annotation, *info.metadata)]
                    if info.metadata
                    else info.annotation
                )
                param: dict[str, Any] = {
                    "name": param_name,
                    "in": "query",
                    "required": info.is_required(),
                    "schema": self.schema_for(field_type),
                }
                if info.description:
                    param["description"] = info.description
                params.append(param)
            return params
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
