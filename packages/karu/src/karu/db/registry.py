"""Per-DB SQLAlchemy Core Table and Column flyweight registry."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from karu.db.dialect import validate_identifier

__all__ = ["TableRegistry"]


class TableRegistry:
    """Instance-scoped MetaData and flyweight Table/Column cache (no globals)."""

    __slots__ = ("_columns", "_tables", "metadata")

    def __init__(self) -> None:
        self.metadata = sa.MetaData()
        self._tables: dict[str, sa.Table] = {}
        self._columns: dict[tuple[str, str], sa.Column[Any]] = {}

    def table(self, name: str) -> sa.Table:
        """Return a cached flyweight sa.Table bound to this registry's MetaData."""
        validate_identifier(name)
        existing = self._tables.get(name)
        if existing is not None:
            return existing
        tbl = sa.Table(name, self.metadata)
        self._tables[name] = tbl
        return tbl

    def column(self, table_name: str, col_name: str) -> sa.Column[Any]:
        """Return a cached flyweight sa.Column for a column or 'table.col' reference."""
        validate_identifier(col_name)
        if "." in col_name:
            target_table, bare_col = col_name.split(".", 1)
        else:
            validate_identifier(table_name)
            target_table, bare_col = table_name, col_name
        key = (target_table, bare_col)
        cached = self._columns.get(key)
        if cached is not None:
            return cached
        tbl = self.table(target_table)
        if bare_col in tbl.c:
            col: sa.Column[Any] = tbl.c[bare_col]
        else:
            col = sa.Column(bare_col)
            tbl.append_column(col)
        self._columns[key] = col
        return col

    def clear(self) -> None:
        """Clear cached tables, columns, and metadata."""
        self._columns.clear()
        self._tables.clear()
        self.metadata = sa.MetaData()
