"""Models with a parent model, where each of the two has a table of its own.

A record then has a row in both, and each row has the key. So two columns can name one record.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapper
from sqlalchemy.sql import visitors

__all__ = ["KeysOfParents"]


class KeysOfParents:
    """Finds the column that a column of a child model repeats."""

    def __init__(self, mappers: Iterable[Mapper[Any]]) -> None:
        self._above = dict[Any, Any]()
        for mapper in mappers:
            condition, own_columns = mapper.inherit_condition, set[Any](mapper.local_table.c)
            for part in () if condition is None else visitors.iterate(condition):
                if isinstance(part, sa.BinaryExpression):
                    pair: Any = (part.left, part.right)
                    own, above = pair if pair[0] in own_columns else reversed(pair)
                    self._above[own] = above

    def top(self, column: Any) -> Any:  # noqa: ANN401 - a column of a table
        """Return the column of the topmost model that has the same value for every record."""
        while (above := self._above.get(column)) is not None:
            column = above
        return column

    def are_one(self, column: Any, other: Any) -> bool:  # noqa: ANN401 - see top()
        """Return whether two columns are the key of one record, and not a reference."""
        return self.top(column) is self.top(other)
