"""What JSON, Pydantic, the API document and the log show of a model."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, ClassVar, cast

import sqlalchemy as sa
from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler, TypeAdapter
from pydantic.errors import PydanticSchemaGenerationError
from pydantic_core import SchemaSerializer, core_schema
from sqlalchemy.orm import Mapper, RelationshipProperty
from sqlalchemy.util import immutabledict

from karu._internal.json import drop_hidden
from karu.orm.types import EncryptedText

__all__ = ["HIDDEN", "Output", "hidden_fields", "hidden_names"]

_MARK = "karu_hidden"

#: Marks a column or relation that stays out of JSON and logs: ``mapped_column(info=orm.HIDDEN)``.
HIDDEN: immutabledict[Any, Any] = immutabledict({_MARK: True})

_REDACTED = "**********"
_LEFT_OUT = object()


def _dump(value: Any, dump: Any) -> Any:
    drop_hidden(type(value))
    return dump(value.__karu_json__())


_SERIALIZATION = core_schema.wrap_serializer_function_ser_schema(
    _dump, schema=core_schema.any_schema()
)


#: The models whose JSON is being written, from the outermost one to the innermost one.
_inside: ContextVar[tuple[Any, ...]] = ContextVar("karu_json_inside", default=())
#: The innermost model, and its relation that leads back to the model around it.
_back: ContextVar[tuple[Any, str | None]] = ContextVar("karu_json_back", default=(None, None))


class Output:
    """Show the loaded columns and relations of a model, without the hidden ones."""

    # The queue reads these two names.
    _karu_hidden_fields: ClassVar[frozenset[str]] = frozenset()
    __karu_refuse_queue__: ClassVar[bool] = True
    #: For a model in a Pydantic field that is typed as something else, such as ``Any``.
    __pydantic_serializer__: ClassVar[SchemaSerializer] = SchemaSerializer(
        core_schema.any_schema(serialization=_SERIALIZATION)
    )

    def __karu_json__(self) -> dict[str, Any]:
        """Return the values that JSON shows. Override it to change them.

        A model that is written as part of a relation leaves out the other side of that relation,
        and every model it is inside. Two that point at each other would never end.
        """
        state = sa.inspect(self)
        hidden = hidden_names(state.mapper)
        values = _columns(state)
        inside, (written, back) = (*_inside.get(), self), _back.get()
        for relation in state.mapper.relationships:
            name = relation.key
            if name in state.dict and name not in hidden and (written, back) != (self, name):
                value = _written(state.dict[name], inside, relation)
                if value is not _LEFT_OUT:
                    values[name] = value
        declared = [field.name for field in dataclasses.fields(cast(Any, self))]
        shown = [name for name in dict.fromkeys((*declared, *values)) if name in values]
        return {name: values[name] for name in shown if name not in hidden}

    def __structlog__(self) -> dict[str, Any]:
        state = sa.inspect(self)
        return _columns(state) | dict.fromkeys(hidden_names(state.mapper), _REDACTED)

    def __repr__(self) -> str:
        """Show the loaded columns. Reading others would need the database."""
        if sa.inspect(self, raiseerr=False) is None:
            return object.__repr__(self)
        shown = ", ".join(f"{name}={value!r}" for name, value in self.__structlog__().items())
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
        if cls.__karu_json__ is not Output.__karu_json__:
            return {"title": cls.__name__}  # it writes keys of its own
        mapper = cast("Mapper[Any]", sa.inspect(cls))
        hidden = hidden_names(mapper)
        fields = {
            attr.key: core_schema.typed_dict_field(
                _column_schema(attr.columns[0]), required=not attr.deferred
            )
            for attr in mapper.column_attrs
            if attr.key not in hidden
        }
        described = handler(core_schema.typed_dict_schema(fields, cls_name=cls.__name__))
        return {"title": cls.__name__, **described}


def hidden_fields(model: type[Any]) -> frozenset[str]:
    """Return the names of a model's fields that must not be shown: hidden or encrypted ones."""
    return hidden_names(cast("Mapper[Any]", sa.inspect(model)))


def hidden_names(mapper: Mapper[Any]) -> frozenset[str]:
    """Return the attributes that are marked as hidden, and the encrypted ones."""
    return _hidden_names(mapper, len(mapper.attrs))


@lru_cache(maxsize=512)
def _hidden_names(mapper: Mapper[Any], _count: int) -> frozenset[str]:
    # An app can add columns to a model later, so the cache depends on their number.
    names = {attr.key for attr in mapper.attrs if attr.info.get(_MARK)}
    for composite in mapper.composites:
        if composite.key in names:
            names.update(attr.key for attr in composite.props)
    for attr in mapper.column_attrs:
        column = attr.columns[0]
        if isinstance(column.type, EncryptedText) or getattr(column, "info", {}).get(_MARK):
            names.add(attr.key)
    return frozenset(names)


def _columns(state: Any) -> dict[str, Any]:
    """Return the columns that can be read without a query."""
    return {
        attr.key: getattr(state.object, attr.key)
        for attr in state.mapper.column_attrs
        if attr.key in state.dict
        # A new object doesn't store the columns that it leaves at their default.
        or not (
            attr.deferred or attr.key in state.expired_attributes or attr.key in state.callables
        )
    }


def _written(value: Any, inside: tuple[Any, ...], relation: RelationshipProperty[Any]) -> Any:
    """Return the JSON of a relation's value, or ``_LEFT_OUT``."""
    token = _inside.set(inside)
    try:
        return _related(value, relation.back_populates)
    finally:
        _inside.reset(token)


def _related(value: Any, back: str | None) -> Any:
    if isinstance(value, Mapping):
        shown = {key: _related(item, back) for key, item in value.items()}
        return {key: item for key, item in shown.items() if item is not _LEFT_OUT}
    if isinstance(value, list | set):
        return [item for item in (_related(v, back) for v in value) if item is not _LEFT_OUT]
    if any(value is outer for outer in _inside.get()):
        return _LEFT_OUT
    if not isinstance(value, Output):
        return value
    token = _back.set((value, back))
    try:
        return value.__karu_json__()
    finally:
        _back.reset(token)


def _column_schema(column: sa.ColumnElement[Any]) -> core_schema.CoreSchema:
    try:
        described = TypeAdapter(column.type.python_type).core_schema
    except (NotImplementedError, PydanticSchemaGenerationError):
        described = core_schema.any_schema()
    nullable = getattr(column, "nullable", True)
    return core_schema.nullable_schema(described) if nullable else described
