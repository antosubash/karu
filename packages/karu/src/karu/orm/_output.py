"""What JSON, Pydantic, the API document and the log show of a model."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any, ClassVar, cast

import sqlalchemy as sa
from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler, TypeAdapter
from pydantic.errors import PydanticSchemaGenerationError
from pydantic_core import SchemaSerializer, core_schema
from sqlalchemy.orm import Mapper
from sqlalchemy.util import immutabledict

from karu._internal.json import drop_hidden
from karu.orm.types import EncryptedText

__all__ = ["HIDDEN", "Output", "hidden_names"]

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

        A relation leaves out the models it is inside, or two that point at each other never end.
        """
        state = sa.inspect(self)
        hidden = hidden_names(state.mapper)
        values = _columns(state)
        token = _inside.set((*_inside.get(), self))
        try:
            for relation in state.mapper.relationships.keys() & state.dict.keys():
                value = _related(state.dict[relation])
                if value is not _LEFT_OUT:
                    values[relation] = value
        finally:
            _inside.reset(token)
        declared = [field.name for field in dataclasses.fields(cast(Any, self))]
        names = [name for name in dict.fromkeys((*declared, *values)) if name in values]
        return {name: values[name] for name in names if name not in hidden}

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


def hidden_names(mapper: Mapper[Any]) -> set[str]:
    """Return the attributes that are marked as hidden, and the encrypted ones."""
    names = {attr.key for attr in mapper.attrs if attr.info.get(_MARK)}
    for attr in mapper.column_attrs:
        column = attr.columns[0]
        if isinstance(column.type, EncryptedText) or getattr(column, "info", {}).get(_MARK):
            names.add(attr.key)
    return names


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


def _related(value: Any) -> Any:
    if isinstance(value, Mapping):
        shown = {key: _related(item) for key, item in value.items()}
        return {key: item for key, item in shown.items() if item is not _LEFT_OUT}
    if isinstance(value, list | set):
        return [item for item in map(_related, value) if item is not _LEFT_OUT]
    if any(value is outer for outer in _inside.get()):
        return _LEFT_OUT
    return value.__karu_json__() if isinstance(value, Output) else value


def _column_schema(column: sa.ColumnElement[Any]) -> core_schema.CoreSchema:
    try:
        described = TypeAdapter(column.type.python_type).core_schema
    except (NotImplementedError, PydanticSchemaGenerationError):
        described = core_schema.any_schema()
    nullable = getattr(column, "nullable", True)
    return core_schema.nullable_schema(described) if nullable else described
