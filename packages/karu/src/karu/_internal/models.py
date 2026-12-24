"""One view of ``karu.model`` dataclasses and SQLAlchemy models, for code that takes both."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = ["ModelInfo", "model_info"]


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """A model's table, and the column that each of its fields is stored in."""

    name: str
    table: str
    columns: dict[str, str]
    #: The fields of the primary key.
    keys: tuple[str, ...]
    #: The SQLAlchemy columns of each field, for an SQLAlchemy model. The key of a subclass with a
    #: table of its own has two: the subclass's and the parent's.
    mapped: dict[str, Sequence[Any]] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """The field of the primary key, which must be a single one."""
        if len(self.keys) != 1:
            raise TypeError(f"{self.name} needs a primary key of one column for this.")
        return self.keys[0]

    @property
    def key_column(self) -> str:
        return self.columns[self.key]

    def column_in(self, table: str, name: str) -> str:
        """Return the column of a field in one of the tables that the model is stored in."""
        for column in self.mapped.get(name, ()):
            if column.table.fullname == table:
                return str(column.name)
        return self.columns[name]


def model_info(model_cls: Any) -> ModelInfo | None:
    """Describe a model class of either kind, or return ``None`` for anything else."""
    spec = getattr(model_cls, "__karu_model_spec__", None)
    if spec is not None:
        columns = dict(spec.field_to_column)
        return ModelInfo(model_cls.__name__, str(spec.table), columns, (spec.pk_field,))
    mapper = getattr(model_cls, "__mapper__", None)
    if mapper is None:
        return None
    fields = {attr.key: attr.columns for attr in mapper.column_attrs}
    mapped = {name: columns for name, columns in fields.items() if hasattr(columns[0], "table")}
    keys = tuple(mapper.get_property_by_column(column).key for column in mapper.primary_key)
    names = {name: columns[0].name for name, columns in mapped.items()}
    return ModelInfo(model_cls.__name__, mapper.local_table.fullname, names, keys, mapped)
