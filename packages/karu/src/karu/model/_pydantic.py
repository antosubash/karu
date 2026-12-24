"""Leave hidden fields out when a model is part of a Pydantic model."""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any

from pydantic import Field
from pydantic.dataclasses import is_pydantic_dataclass, rebuild_dataclass
from pydantic_core import SchemaSerializer, core_schema

from karu._internal.json import visible_fields

__all__ = ["hide_from_pydantic"]

#: For a model in a field that is typed as something else, such as ``Any``.
_SERIALIZER = SchemaSerializer(
    core_schema.any_schema(
        serialization=core_schema.wrap_serializer_function_ser_schema(
            lambda value, dump: dump(visible_fields(value)), schema=core_schema.any_schema()
        )
    )
)


def hide_from_pydantic(cls: type[Any], hidden: frozenset[str]) -> None:
    """Make Pydantic dump the dataclass ``cls`` without its hidden fields. It validates them."""
    if not hidden:
        return
    for field in dataclasses.fields(cls):
        if field.name in hidden:
            declared: Any = field.type
            field.type = Annotated[declared, Field(exclude=True)]
    target: Any = cls
    if is_pydantic_dataclass(cls):
        for name in hidden:
            target.__pydantic_fields__[name].exclude = True
        rebuild_dataclass(target, force=True)
    else:
        target.__pydantic_serializer__ = _SERIALIZER
