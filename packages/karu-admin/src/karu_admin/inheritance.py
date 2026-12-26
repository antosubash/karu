"""Models with a parent model, where each of the two has a table of its own.

A record then has a row in both, and each row has the key. So two columns can name one record.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.orm import Mapper

__all__ = ["KeysOfParents"]


class KeysOfParents:
    """Tells the key that a child model shares with its parents from a reference."""

    def __init__(self, mappers: Iterable[Mapper[Any]]) -> None:
        self._tables_above = {
            mapper.local_table: {parent.local_table for parent in mapper.inherits.iterate_to_root()}
            for mapper in mappers
            if mapper.inherits is not None and not (mapper.single or mapper.concrete)
        }

    def top(self, column: sa.Column[Any]) -> sa.Column[Any]:
        """Return the key of the topmost model if the column is the key of its child.

        A foreign key from the one primary key to the other is never a reference: both rows are
        the same record. Any other column stays as it is.
        """
        while (above := self._above(column)) is not None:
            column = above
        return column

    def _above(self, column: sa.Column[Any]) -> sa.Column[Any] | None:
        tables = self._tables_above.get(column.table, set())
        for key in column.foreign_keys if column.primary_key else ():
            try:
                target = key.column
            except NoReferencedTableError:  # the app has no model for that table
                continue
            if target.primary_key and target.table in tables:
                return target
        return None

    def are_one(self, column: sa.Column[Any], other: sa.Column[Any]) -> bool:
        """Return whether two columns are the key of one record, and not a reference."""
        return self.top(column) is self.top(other)
