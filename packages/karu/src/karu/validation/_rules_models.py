"""What ``Unique`` and ``Exists`` ask the database about a class mapped with SQLAlchemy."""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, time
from enum import Enum
from itertools import batched
from typing import Any, Self
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, StatementError

from karu._internal.models import is_mapped

__all__ = ["ModelRows", "ignored_key", "refused_by_type"]


_PLAIN = (str, int, float)


def ignored_key(row: Any) -> tuple[str, Any]:
    """Return the key column of a model object and its value, for a query on a table's name."""
    mapper = type(row).__mapper__
    if len(mapper.primary_key) != 1:
        raise TypeError(f"Pass the class {type(row).__name__}, whose key has several columns.")
    return mapper.primary_key[0].name, mapper.primary_key_from_instance(row)[0]


def refused_by_type(exc: BaseException) -> bool:
    """Return True if a column's type refused a value before it was sent to the database."""
    cause = exc if isinstance(exc, StatementError) else exc.__cause__
    return isinstance(cause, StatementError) and not isinstance(cause, DBAPIError)


@dataclass(frozen=True, slots=True)
class ModelRows:
    """The rows of a model, with the methods that the rules use of the query builder's ``Query``.

    Deleted rows count, as they do for a unique index.
    """

    db: Any
    model: type[Any]
    #: The table to read without a condition on the class, or ``None`` to read the class.
    table: Any = None
    conditions: tuple[Any, ...] = ()

    @classmethod
    def of_table(cls, db: Any, model: type[Any], names: Iterable[str]) -> Self:
        """Look at every row that a unique index on the columns covers.

        They can be in the table of a parent class, which has the rows of other classes too.
        """
        mapper = sa.inspect(model)
        columns = [mapper.columns[name] for name in names]
        tables = [parent.persist_selectable for parent in mapper.iterate_to_root()]
        whole = [table for table in tables if all(table.c.contains_column(col) for col in columns)]
        return cls(db, model, whole[-1])

    def _column(self, name: str) -> Any:
        if self.table is None:
            return getattr(self.model, name)
        return sa.inspect(self.model).columns[name]

    def where(self, name: str, value: Any) -> Self:
        column = self._column(name)
        condition = sa.false()
        with contextlib.suppress(ValueError):  # the text isn't a number or UUID, so no row has it
            condition = column == _fitted(column, value)
        return replace(self, conditions=(*self.conditions, condition))

    def except_row(self, ignore: Any, name: str) -> Self:
        """Leave out a model object, or the row with a value in a column, by default its key."""
        key = sa.inspect(self.model).primary_key
        if is_mapped(type(ignore)):
            columns, values = key, sa.inspect(type(ignore)).primary_key_from_instance(ignore)
        else:
            columns, values = key if name == "id" else (self._column(name),), [ignore]
        if len(columns) != len(values):
            name = self.model.__name__
            raise TypeError(f"Pass a {name} to ignore: its key has several columns.")
        try:
            same = [col == _fitted(col, value) for col, value in zip(columns, values, strict=True)]
        except ValueError:
            return self
        return replace(self, conditions=(*self.conditions, sa.not_(sa.and_(*same))))

    def _limits(self) -> list[Any]:
        """Look only at the rows of the current tenant, if the model's rows have one."""
        from karu.orm.tenants import TenantOwned, tenant_condition

        if not issubclass(self.model, TenantOwned):
            return []
        condition = tenant_condition(self.model, self._column(self.model.__tenant_column__))
        return [] if condition is None else [condition]

    async def exists(self) -> bool:
        return (await self._answers([self]))[0]

    async def exists_each(self, name: str, values: Iterable[Any]) -> list[bool]:
        """Return, for each value, whether a row has it."""
        answers: list[bool] = []
        for batch in batched(values, 500):
            answers += await self._answers([self.where(name, value) for value in batch])
        return answers

    async def _answers(self, queries: list[Self]) -> list[bool]:
        source = self.model if self.table is None else self.table
        limits = self._limits()
        checks = [
            sa.select(sa.literal(1)).select_from(source).where(*query.conditions, *limits).exists()
            for query in queries
        ]
        stmt = sa.select(*(check.label(f"v{idx}") for idx, check in enumerate(checks)))

        async def run(conn: Any) -> Any:
            return (await conn.execute(stmt)).one()

        return [bool(answer) for answer in await self.db._run_read(run, sql_hint=stmt)]


def _fitted(column: Any, value: Any) -> Any:
    """Return a value from a form as the type of the column, which PostgreSQL needs."""
    kind = None
    with contextlib.suppress(NotImplementedError, AttributeError):  # a hybrid property has no type
        kind = column.type.python_type
    if isinstance(value, Enum) and kind in _PLAIN:
        value = value.value
    if kind is str and isinstance(value, (UUID, date, time)):
        return str(value)
    if kind in (int, UUID) and isinstance(value, str):
        return kind(value)
    return value
