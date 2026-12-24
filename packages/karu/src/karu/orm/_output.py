"""What JSON, Pydantic, the API document and the log show of a model."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any, ClassVar, cast

import sqlalchemy as sa
from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler, TypeAdapter
from pydantic.errors import PydanticSchemaGenerationError
from pydantic_core import SchemaSerializer, core_schema
from sqlalchemy import event
from sqlalchemy.orm import Mapper
from sqlalchemy.util import immutabledict

from karu._internal.json import drop_hidden
from karu.orm.types import EncryptedText

__all__ = ["HIDDEN", "Output"]

#: Marks a column or relation that stays out of JSON and logs: ``mapped_column(info=orm.HIDDEN)``.
HIDDEN: immutabledict[Any, Any] = immutabledict({"karu_hidden": True})

_REDACTED = "**********"


def _dump(value: Any, dump: Any) -> Any:
    drop_hidden(type(value))
    return dump(value.__karu_json__())


_SERIALIZATION = core_schema.wrap_serializer_function_ser_schema(
    _dump, schema=core_schema.any_schema()
)


class Output:
    """Show the loaded columns and relations of a model, without the hidden ones."""

    # Karu's JSON encoder, log and queue read these two names.
    _karu_hidden_fields: ClassVar[frozenset[str]] = frozenset()
    __karu_refuse_queue__: ClassVar[bool] = True
    #: For a model in a Pydantic field that is typed as something else, such as ``Any``.
    __pydantic_serializer__: ClassVar[SchemaSerializer] = SchemaSerializer(
        core_schema.any_schema(serialization=_SERIALIZATION)
    )

    def __karu_json__(self) -> dict[str, Any]:
        """Return the values that JSON shows. Override it to change them."""
        return _visible(self, ())

    def __structlog__(self) -> dict[str, Any]:
        return _columns(self)

    def __repr__(self) -> str:
        """Show the loaded columns. Reading others would need the database."""
        if sa.inspect(self, raiseerr=False) is None:
            return object.__repr__(self)
        shown = ", ".join(f"{name}={value!r}" for name, value in _columns(self).items())
        return f"{type(self).__name__}({shown})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: Any, _handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.is_instance_schema(cls, serialization=_SERIALIZATION)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        """Describe the columns. Which relations are loaded depends on the query."""
        mapper = cast("Mapper[Any]", sa.inspect(cls))
        fields = {
            name: core_schema.typed_dict_field(_column_schema(column))
            for name, column in mapper.columns.items()
            if name not in cls._karu_hidden_fields
        }
        described = handler(core_schema.typed_dict_schema(fields, cls_name=cls.__name__))
        return {"title": cls.__name__, **described}


@event.listens_for(Output, "after_mapper_constructed", propagate=True)
def _find_hidden(mapper: Mapper[Any], model: type[Output]) -> None:
    marked = {
        name
        for name, attribute in mapper.all_orm_descriptors.items()
        if getattr(attribute, "info", {}).get("karu_hidden")
    }
    encrypted = {
        name for name, column in mapper.columns.items() if isinstance(column.type, EncryptedText)
    }
    model._karu_hidden_fields = frozenset(marked | encrypted)


def _columns(model: Output) -> dict[str, Any]:
    state = sa.inspect(model)
    hidden = model._karu_hidden_fields
    return {
        attr.key: _REDACTED if attr.key in hidden else getattr(model, attr.key)
        for attr in state.mapper.column_attrs
        if attr.key not in state.unloaded
    }


def _visible(model: Output, parents: tuple[Output, ...]) -> dict[str, Any]:
    """Return the loaded, visible attributes. A relation leaves out the models it is inside."""
    state = sa.inspect(model)
    skipped = model._karu_hidden_fields | state.unloaded
    names = [f.name for f in dataclasses.fields(cast(Any, model))]
    names += [attr.key for attr in state.mapper.column_attrs if attr.key not in names]
    relations = state.mapper.relationships
    parents = (*parents, model)
    out: dict[str, Any] = {}
    for name in names:
        if name in skipped:
            continue
        value = getattr(model, name)
        if name in relations:
            if any(value is parent for parent in parents):
                continue
            value = _related(value, parents)
        out[name] = value
    return out


def _related(value: Any, parents: tuple[Output, ...]) -> Any:
    if isinstance(value, Output):
        own = type(value).__karu_json__ is not Output.__karu_json__
        return value.__karu_json__() if own else _visible(value, parents)
    if isinstance(value, Mapping):
        return {key: _related(item, parents) for key, item in value.items()}
    if isinstance(value, list | set):
        others = (item for item in value if not any(item is parent for parent in parents))
        return [_related(item, parents) for item in others]
    return value


def _column_schema(column: sa.ColumnElement[Any]) -> core_schema.CoreSchema:
    try:
        described = TypeAdapter(column.type.python_type).core_schema
    except (NotImplementedError, PydanticSchemaGenerationError):
        described = core_schema.any_schema()
    nullable = getattr(column, "nullable", True)
    return core_schema.nullable_schema(described) if nullable else described
