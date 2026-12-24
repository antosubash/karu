"""Leave hidden fields out when a model is part of a Pydantic model."""

from __future__ import annotations

import dataclasses
from copy import copy
from functools import partial
from typing import Annotated, Any

from pydantic import Field
from pydantic.dataclasses import is_pydantic_dataclass, rebuild_dataclass
from pydantic_core import SchemaSerializer, core_schema

from karu._internal.json import drop_hidden, visible_fields

__all__ = ["hide_from_pydantic"]


def _dump_visible(value: Any, dump: Any) -> Any:
    drop_hidden(type(value))
    return dump(visible_fields(value))


#: For a model in a field that is typed as something else, such as ``Any``.
_SERIALIZER = SchemaSerializer(
    core_schema.any_schema(
        serialization=core_schema.wrap_serializer_function_ser_schema(
            _dump_visible, schema=core_schema.any_schema()
        )
    )
)


def hide_from_pydantic(cls: type[Any], hidden: frozenset[str]) -> None:
    """Make Pydantic dump the dataclass ``cls`` without its hidden fields. It validates them."""
    if not hidden:
        return
    target: Any = cls
    exclude = partial(drop_hidden, cls)
    # Copied, as a subclass may share the fields of its parent, which can show them.
    target.__dataclass_fields__ = {n: copy(f) for n, f in target.__dataclass_fields__.items()}
    for field in dataclasses.fields(cls):
        if field.name in hidden:
            declared: Any = field.type
            field.type = Annotated[declared, Field(exclude_if=exclude)]
    if is_pydantic_dataclass(cls):
        for name in hidden & target.__pydantic_fields__.keys():
            target.__pydantic_fields__[name].exclude_if = exclude
        rebuild_dataclass(target, force=True, raise_errors=False)
    else:
        target.__pydantic_serializer__ = _SERIALIZER
