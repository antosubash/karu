"""Fluent dialect-neutral Blueprint DSL for table creation and alteration."""

from __future__ import annotations

from collections.abc import Sequence

from karu.db.dialect import validate_identifier
from karu.schema.columns import CheckDef, ColumnDef, ForeignKeyDef, IndexDef

__all__ = ["Blueprint"]


type _Columns = str | Sequence[str]


def _listed_cols(cols: tuple[_Columns, ...]) -> tuple[str, ...]:
    """Return the columns of ``("a", "b")`` or ``(["a", "b"],)``."""
    if len(cols) == 1:
        return _normalize_cols(cols[0])
    names = [col for col in cols if isinstance(col, str)]
    if len(names) < len(cols):
        raise TypeError(
            "Give the columns as names or as one list. The name of the rule goes in name=."
        )
    return _normalize_cols(names)


def _normalize_cols(cols: _Columns) -> tuple[str, ...]:
    items = (cols,) if isinstance(cols, str) else tuple(cols)
    if not items:
        raise ValueError("At least one column name is required.")
    for c in items:
        validate_identifier(c)
    return items


class Blueprint:
    """Declarative schema blueprint collecting columns, constraints, and alter ops."""

    def __init__(self, table: str) -> None:
        self.table = validate_identifier(table)
        self.columns: list[ColumnDef] = []
        self.primary_keys: tuple[str, ...] = ()
        self.primary_name: str | None = None
        self.indexes: list[IndexDef] = []
        self.uniques: list[IndexDef] = []
        self.foreign_keys: list[ForeignKeyDef] = []
        self.checks: list[CheckDef] = []
        self.dropped_columns: list[str] = []
        self.renamed_columns: list[tuple[str, str]] = []
        self.dropped_indexes: list[str] = []
        self.dropped_uniques: list[str] = []
        self.dropped_foreigns: list[str] = []

    def _add(self, col: ColumnDef) -> ColumnDef:
        validate_identifier(col.name)
        self.columns.append(col)
        return col

    def id(self, name: str = "id") -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="id", is_primary=True, is_autoincrement=True))

    def uuid(self, name: str = "id") -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="uuid"))

    def ulid(self, name: str = "id") -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="ulid"))

    def string(self, name: str, length: int = 255) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="string", length=length))

    def text(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="text"))

    def integer(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="integer"))

    def big_integer(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="big_integer"))

    def small_integer(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="small_integer"))

    def boolean(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="boolean"))

    def float_(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="float"))

    def decimal(self, name: str, precision: int = 10, scale: int = 2) -> ColumnDef:
        """Exact number with ``precision`` digits, of which ``scale`` after the point.

        SQLite holds values of up to 15 digits and refuses longer ones.
        """
        if not 0 <= scale <= precision or precision < 1:
            raise ValueError(f"decimal({precision}, {scale}): the scale is part of the precision.")
        return self._add(ColumnDef(name=name, kind="decimal", precision=precision, scale=scale))

    def date(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="date"))

    def time(self, name: str) -> ColumnDef:
        """Time of day without a date (``TIME``); reads back as ``datetime.time``."""
        return self._add(ColumnDef(name=name, kind="time"))

    def datetime(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="datetime"))

    def timestamp(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="timestamp"))

    def timestamp_tz(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="timestamp_tz"))

    def timestamps(self) -> None:
        self.timestamp("created_at").nullable()
        self.timestamp("updated_at").nullable()

    def timestamps_tz(self) -> None:
        self.timestamp_tz("created_at").nullable()
        self.timestamp_tz("updated_at").nullable()

    def soft_deletes(self, name: str = "deleted_at") -> ColumnDef:
        return self.timestamp(name).nullable()

    def soft_deletes_tz(self, name: str = "deleted_at") -> ColumnDef:
        return self.timestamp_tz(name).nullable()

    def json(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="json"))

    def jsonb(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="jsonb"))

    def binary(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="binary"))

    def vector(self, name: str, dimensions: int) -> ColumnDef:
        if dimensions <= 0:
            raise ValueError(f"vector dimensions must be positive, got {dimensions}.")
        return self._add(ColumnDef(name=name, kind="vector", dimensions=dimensions))

    def foreign_id(self, name: str) -> ColumnDef:
        return self._add(ColumnDef(name=name, kind="big_integer"))

    def primary(self, *cols: _Columns, name: str | None = None) -> Blueprint:
        """Declare a primary key: ``primary("a", "b")`` or ``primary(["a", "b"])``."""
        validated = _listed_cols(cols)
        if name is not None:
            validate_identifier(name)
        self.primary_keys = validated
        self.primary_name = name
        return self

    def index(
        self,
        *cols: _Columns,
        name: str | None = None,
        unique: bool = False,
        where: str | None = None,
        online: bool = False,
    ) -> Blueprint:
        """Add one index over all the columns: ``index("a", "b")`` or ``index(["a", "b"])``."""
        validated = _listed_cols(cols)
        if name is not None:
            validate_identifier(name)
        self.indexes.append(
            IndexDef(columns=validated, name=name, unique=unique, where=where, online=online)
        )
        return self

    def unique(self, *cols: _Columns, name: str | None = None) -> Blueprint:
        """Refuse rows that repeat all the columns: ``unique("a", "b")`` or ``unique(["a", "b"])``.

        Call it once for each column that must be unique by itself.
        """
        validated = _listed_cols(cols)
        if name is not None:
            validate_identifier(name)
        self.uniques.append(IndexDef(columns=validated, name=name, unique=True))
        return self

    def foreign(
        self,
        cols: str | Sequence[str],
        ref_table: str,
        ref_cols: str | Sequence[str] = ("id",),
        name: str | None = None,
        *,
        on_delete: str | None = None,
        on_update: str | None = None,
    ) -> Blueprint:
        local_cols = _normalize_cols(cols)
        validate_identifier(ref_table)
        target_cols = _normalize_cols(ref_cols)
        if name is not None:
            validate_identifier(name)
        self.foreign_keys.append(
            ForeignKeyDef(
                columns=local_cols,
                ref_table=ref_table,
                ref_columns=target_cols,
                name=name,
                on_delete=on_delete,
                on_update=on_update,
            )
        )
        return self

    def check(self, sql: str, name: str | None = None) -> Blueprint:
        if name is not None:
            validate_identifier(name)
        self.checks.append(CheckDef(sql=sql, name=name))
        return self

    def drop_column(self, *cols: str) -> Blueprint:
        for c in _normalize_cols(cols):
            self.dropped_columns.append(c)
        return self

    def rename_column(self, old: str, new: str) -> Blueprint:
        self.renamed_columns.append((validate_identifier(old), validate_identifier(new)))
        return self

    def drop_index(self, name: str) -> Blueprint:
        self.dropped_indexes.append(validate_identifier(name))
        return self

    def drop_unique(self, name: str) -> Blueprint:
        """Drop a unique rule by its name, which is ``uq_<table>_<columns>`` unless you gave one."""
        self.dropped_uniques.append(validate_identifier(name))
        return self

    def drop_foreign(self, name: str) -> Blueprint:
        self.dropped_foreigns.append(validate_identifier(name))
        return self
