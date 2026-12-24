"""What ``Unique`` and ``Exists`` ask the database about a class mapped with SQLAlchemy."""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, time
from itertools import batched
from typing import Any, Self
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, StatementError

__all__ = ["ModelRows", "ignored_key", "is_mapped", "refused_by_type"]


def is_mapped(target: Any) -> bool:
    return isinstance(target, type) and getattr(target, "__mapper__", None) is not None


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
    entity: type[Any]
    conditions: tuple[Any, ...] = ()

    @classmethod
    def of_table(cls, db: Any, target: type[Any], names: Iterable[str]) -> Self:
        """Look at every row that a unique index on the columns covers.

        They can be in the table of a parent class, which has the rows of other classes too.
        """
        owners = [getattr(getattr(target, name), "property", None) for name in names]
        mappers = [target.__mapper__ if owner is None else owner.parent for owner in owners]
        lowest = max(mappers, key=lambda mapper: len(list(mapper.iterate_to_root())))
        return cls(db, lowest.class_)

    def where(self, name: str, value: Any) -> Self:
        column = getattr(self.entity, name)
        condition = sa.false()
        with contextlib.suppress(ValueError):  # the text isn't a number or UUID, so no row has it
            condition = column == _fitted(column, value)
        return replace(self, conditions=(*self.conditions, condition))

    def except_row(self, ignore: Any, name: str) -> Self:
        """Leave out a model object, or the row with a value in a column, by default its key."""
        mapper = self.entity.__mapper__
        if is_mapped(type(ignore)):
            columns = mapper.primary_key
            values = type(ignore).__mapper__.primary_key_from_instance(ignore)
        else:
            columns = mapper.primary_key if name == "id" else (getattr(self.entity, name),)
            values = [ignore]
        if len(columns) != len(values):
            raise TypeError(
                f"Pass a {self.entity.__name__} to ignore: its key has several columns."
            )
        try:
            same = [col == _fitted(col, value) for col, value in zip(columns, values, strict=True)]
        except ValueError:
            return self
        return replace(self, conditions=(*self.conditions, sa.not_(sa.and_(*same))))

    async def exists(self) -> bool:
        return (await self._answers([self]))[0]

    async def exists_each(self, name: str, values: Iterable[Any]) -> list[bool]:
        """Return, for each value, whether a row has it."""
        answers: list[bool] = []
        for batch in batched(values, 500):
            answers += await self._answers([self.where(name, value) for value in batch])
        return answers

    async def _answers(self, queries: list[Self]) -> list[bool]:
        checks = [
            sa.select(sa.literal(1)).select_from(query.entity).where(*query.conditions).exists()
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
    if kind is str and isinstance(value, (UUID, date, time)):
        return str(value)
    if kind in (int, UUID) and isinstance(value, str):
        return kind(value)
    return value
