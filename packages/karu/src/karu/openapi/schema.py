"""JSON Schema 2020-12 / OpenAPI 3.1 schema extraction and $ref hoisting."""

from __future__ import annotations

import contextlib
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import UnionType
from typing import Annotated, Any, TypedDict, Union, get_args, get_origin, is_typeddict
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter
from pydantic import SecretStr as PydanticSecretStr
from pydantic.fields import FieldInfo
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, JsonSchemaValue
from pydantic_core import MISSING, PydanticUndefined, core_schema

from karu._internal.annotations import (
    adapter_for,
    annotation_of,
    declared_fields,
    field_infos,
    input_keys,
    type_key,
    union_choices,
    unwrap,
)
from karu._internal.json import SecretStr, is_secret_type
from karu._internal.routepattern import PARAM_TYPE_PATTERNS
from karu.pagination.cursor import CursorPaginator
from karu.pagination.paginator import Paginator, SimplePaginator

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


# What the paginators write as JSON, which is not what their fields are.
class CursorPage[T](TypedDict):
    items: list[T]
    per_page: int
    next_cursor: str | None
    prev_cursor: str | None
    has_more: bool


_Positions = TypedDict("_Positions", {"from": int | None, "to": int | None})


class SimplePage[T](_Positions):
    items: list[T]
    per_page: int
    current_page: int
    next_page: int | None
    previous_page: int | None
    has_more_pages: bool


class Page[T](SimplePage[T]):
    total: int
    last_page: int


_PAGES: dict[Any, Any] = {
    CursorPaginator: CursorPage,
    SimplePaginator: SimplePage,
    Paginator: Page,
}


def _as_written(tp: Any) -> Any:
    """Return the type that describes the JSON of a paginator, also inside a list or union."""
    origin, args = get_origin(tp), get_args(tp)
    if (page := _PAGES.get(origin or tp)) is not None:
        return page[args[0]] if args else page[Any]
    if origin is Annotated:
        inner = _as_written(args[0])
        return tp if inner is args[0] else Annotated[(inner, *tp.__metadata__)]
    written = tuple(_as_written(arg) for arg in args)
    if all(new is old for new, old in zip(written, args, strict=True)):
        return tp
    if origin in (Union, UnionType):
        return Union[written]  # noqa: UP007
    return origin[written]


class _KaruJsonSchemaGenerator(GenerateJsonSchema):
    """Fail-safe JSON Schema generator handling Karu SecretStr/Encrypted/Hidden types."""

    def _get_alias_name(self, field: Any, name: str) -> str:
        # Karu's JSON encoder writes field names unless the model's config asks for aliases.
        if self.mode == "serialization" and not self._config.serialize_by_alias:
            return name
        return super()._get_alias_name(field, name)

    def dataclass_schema(self, schema: core_schema.DataclassSchema) -> JsonSchemaValue:
        out = super().dataclass_schema(schema)
        if self.mode == "serialization":  # Karu's encoder leaves these out of a model
            hidden = getattr(schema["cls"], "_karu_hidden_fields", frozenset())
            for name in hidden:
                out.get("properties", {}).pop(name, None)
            if required := out.pop("required", None):
                required = [name for name in required if name not in hidden]
                if required:
                    out["required"] = required
        return out

    def handle_invalid_for_json_schema(self, schema: Any, error_info: str) -> JsonSchemaValue:
        return _redacted_schema(schema.get("cls")) or {}


def _redacted_schema(tp: Any) -> dict[str, Any] | None:
    """Return the schema that stands for a secret type, or None for any other type."""
    origin = get_origin(tp) or tp
    if origin in (SecretStr, PydanticSecretStr) or getattr(origin, "__karu_refuse_json__", False):
        return dict(_PASSWORD_SCHEMA)
    return dict(_WRITE_ONLY_STRING_SCHEMA) if is_secret_type(origin) else None


def is_schema_candidate(tp: Any) -> bool:
    """Return True if a type annotation represents a structured API payload/response."""
    tp = unwrap(tp)
    if choices := union_choices(tp):
        return any(is_schema_candidate(choice) for choice in choices)
    origin = get_origin(tp) or tp
    if hasattr(origin, "__karu_json__") and not hasattr(origin, "__get_pydantic_json_schema__"):
        return False  # it writes keys of its own, which the annotation doesn't tell
    if origin in (list, tuple, set, frozenset, dict):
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
    if is_typeddict(origin := get_origin(owner) or owner):
        return name in origin.__required_keys__
    return field_infos(owner)[name].is_required()


def _with_default(info: FieldInfo) -> Any:
    """Return a field's annotation, with its default when that says more than "may be left out"."""
    annotation: Any = annotation_of(info)
    if any(info.default is unset for unset in (None, PydanticUndefined, MISSING)):
        return annotation
    return Annotated[annotation, Field(default=info.default)]


@dataclass(frozen=True, slots=True)
class _Pending:
    """A schema that has been handed out and waits for its content."""

    tp: Any
    mode: JsonSchemaMode
    adapter: TypeAdapter[Any]
    schema: dict[str, Any]


def _generate(pending: Sequence[_Pending]) -> tuple[list[JsonSchemaValue], dict[str, Any]]:
    """Return one schema per entry, and the components they share."""
    schemas, shared = TypeAdapter.json_schemas(
        [(index, entry.mode, entry.adapter) for index, entry in enumerate(pending)],
        ref_template="#/components/schemas/{model}",
        schema_generator=_KaruJsonSchemaGenerator,
    )
    ordered = [schemas[index, entry.mode] for index, entry in enumerate(pending)]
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
        if mode == "serialization":
            tp = _as_written(tp)
        if tp is None:
            return {"type": "null"}
        redacted = _redacted_schema(unwrap(tp))
        if redacted is not None:
            return redacted
        schema: dict[str, Any] = {}
        with contextlib.suppress(TypeError):  # unhashable annotation metadata
            if (known := self._known.setdefault((mode, type_key(tp)), schema)) is not schema:
                return known
        try:
            self._pending.append(_Pending(tp, mode, adapter_for(tp), schema))
        except Exception:
            schema.update(self._outline(tp, mode))
        return schema

    def _outline(self, tp: Any, mode: JsonSchemaMode) -> dict[str, Any]:
        """Describe the outer shape of a type that Pydantic can't describe as a whole."""
        tp = unwrap(tp)
        origin, args = get_origin(tp), get_args(tp)
        if origin is list:
            return {"type": "array", "items": self.schema_for(args[0], mode)}
        if origin is dict:
            return {"type": "object", "additionalProperties": self.schema_for(args[1], mode)}
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            return {"title": tp.__name__, "type": "object"}
        return {}  # allows anything

    def resolve(self) -> dict[str, dict[str, Any]]:
        """Fill in every schema handed out by ``schema_for`` and return the shared components."""
        try:
            schemas, components = _generate(self._pending)
        except Exception:  # one type's own schema hook failed
            described: list[_Pending] = []
            while self._pending:  # an outline can add the types inside it
                entry = self._pending.pop(0)
                if _can_generate(entry):
                    described.append(entry)
                else:
                    entry.schema.update(self._outline(entry.tp, entry.mode))
            self._pending = described
            schemas, components = _generate(described)
        for entry, generated in zip(self._pending, schemas, strict=True):
            entry.schema.update(generated)
        return components

    def query_parameters_for(self, query_spec: Any) -> list[dict[str, Any]]:
        """Build OpenAPI query parameter objects from a BaseModel or {name: type} mapping."""
        if query_spec is None:
            return []
        params: list[dict[str, Any]] = []
        infos = field_infos(query_spec)
        for field_name, info in infos.items():
            # A nested alias path has no query-string form, so the field's own name stands in.
            keys = (key for key in input_keys(query_spec, field_name, info) if len(key) == 1)
            param: dict[str, Any] = {
                "name": str(next(keys, (field_name,))[0]),
                "in": "query",
                "required": _is_required(query_spec, field_name),
                "schema": self.schema_for(_with_default(info)),
            }
            if info.description:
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
