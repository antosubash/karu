"""Per-DB SQLAlchemy Core Table and Column flyweight registry."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from karu.db.dialect import validate_identifier

__all__ = ["TableRegistry"]


class TableRegistry:
    """One DB's tables and the columns queries have named so far."""

    __slots__ = ("metadata", "selects", "writes")

    def __init__(self) -> None:
        self.metadata = sa.MetaData()
        #: Statements to use again, see ``karu.db._known_selects``.
        self.selects: dict[Any, Any] = {}
        #: Cached write statements (INSERT / UPSERT) keyed by shape.
        self.writes: dict[Any, Any] = {}

    def table(self, name: str) -> sa.Table:
        """Return the ``sa.Table`` for ``name``, the same one each time."""
        existing = self.metadata.tables.get(validate_identifier(name))
        return sa.Table(name, self.metadata) if existing is None else existing

    def column(self, table_name: str, col_name: str) -> sa.Column[Any]:
        """Return the column for a 'col' or 'table.col' reference, the same one each time."""
        target, _, bare = validate_identifier(col_name).rpartition(".")
        table = self.table(target or table_name)
        if bare not in table.c:
            table.append_column(sa.Column(bare))
        return table.c[bare]
