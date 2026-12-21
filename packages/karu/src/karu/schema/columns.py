"""Schema column, index, foreign key, and check constraint definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

from karu.db.dialect import validate_identifier
from karu.db.errors import DialectCapabilityError

__all__ = [
    "CheckDef",
    "ColumnDef",
    "ForeignKeyDef",
    "IndexDef",
    "VectorType",
    "compile_server_default",
]

_MISSING: Any = object()


class VectorType(sa.types.UserDefinedType[Any]):
    """pgvector column type compiling to vector(N) on PostgreSQL."""

    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        if dimensions <= 0:
            raise ValueError(f"vector dimensions must be positive, got {dimensions}.")
        self.dimensions = dimensions

    def get_col_spec(self, **_kw: Any) -> str:
        return f"vector({self.dimensions})"


def compile_server_default(value: Any, dialect_name: str) -> Any:
    """Compile a literal Python server default safely for the target dialect."""
    if value is None:
        return None
    sa_dialect: Any = postgresql.dialect() if dialect_name == "postgresql" else sqlite.dialect()
    if isinstance(value, bool):
        return (
            sa.text("true" if value else "false")
            if dialect_name == "postgresql"
            else sa.text("1" if value else "0")
        )
    if isinstance(value, (int, float)):
        return sa.text(str(value))
    compiled = sa.literal(value).compile(
        dialect=sa_dialect,
        compile_kwargs={"literal_binds": True},
    )
    return sa.text(str(compiled))


@dataclass(frozen=True, slots=True)
class IndexDef:
    """Immutable index specification attached to a Blueprint."""

    columns: tuple[str, ...]
    name: str | None = None
    unique: bool = False
    where: str | None = None
    online: bool = False


@dataclass(frozen=True, slots=True)
class ForeignKeyDef:
    """Immutable foreign key constraint specification."""

    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]
    name: str | None = None
    on_delete: str | None = None
    on_update: str | None = None


@dataclass(frozen=True, slots=True)
class CheckDef:
    """Immutable CHECK constraint specification."""

    sql: str
    name: str | None = None


@dataclass(slots=True)
class ColumnDef:
    """Fluent column builder supporting create and alter Blueprint operations."""

    name: str
    kind: str
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    dimensions: int | None = None
    is_nullable: bool = False
    has_default: bool = False
    default_value: Any = field(default=_MISSING)
    is_unique: bool = False
    unique_name: str | None = None
    is_indexed: bool = False
    index_name: str | None = None
    is_primary: bool = False
    is_autoincrement: bool = False
    is_unsigned: bool = False
    is_change: bool = False
    generated_expr: str | None = None
    generated_stored: bool = True
    fk_ref: ForeignKeyDef | None = None

    def nullable(self, flag: bool = True) -> ColumnDef:
        self.is_nullable = bool(flag)
        return self

    def default(self, value: Any) -> ColumnDef:
        self.has_default = True
        self.default_value = value
        return self

    def unique(self, name: str | None = None) -> ColumnDef:
        if name is not None:
            validate_identifier(name)
        self.is_unique = True
        self.unique_name = name
        return self

    def index(self, name: str | None = None) -> ColumnDef:
        if name is not None:
            validate_identifier(name)
        self.is_indexed = True
        self.index_name = name
        return self

    def primary(self) -> ColumnDef:
        self.is_primary = True
        return self

    def unsigned(self) -> ColumnDef:
        self.is_unsigned = True
        return self

    def change(self) -> ColumnDef:
        self.is_change = True
        return self

    def generated_as(self, expr: str, *, stored: bool = True) -> ColumnDef:
        self.generated_expr = expr
        self.generated_stored = stored
        return self

    def references(
        self,
        table: str,
        column: str = "id",
        *,
        on_delete: str | None = None,
        on_update: str | None = None,
    ) -> ColumnDef:
        validate_identifier(table)
        validate_identifier(column)
        self.fk_ref = ForeignKeyDef(
            columns=(self.name,),
            ref_table=table,
            ref_columns=(column,),
            on_delete=on_delete,
            on_update=on_update,
        )
        return self

    def constrained(
        self,
        table: str | None = None,
        column: str = "id",
        *,
        on_delete: str | None = None,
        on_update: str | None = None,
    ) -> ColumnDef:
        if table is None:
            if not self.name.endswith("_id") or len(self.name) <= 3:
                raise ValueError(
                    f"Cannot infer referenced table from column {self.name!r}; pass table=."
                )
            stem = self.name[:-3]
            table = stem if stem.endswith("s") else f"{stem}s"
        return self.references(table, column, on_delete=on_delete, on_update=on_update)

    def compile_type(self, dialect_name: str) -> sa.types.TypeEngine[Any]:
        is_pg = dialect_name == "postgresql"
        kind = self.kind
        if kind == "id":
            return sa.BigInteger() if is_pg else sa.Integer()
        if kind == "uuid":
            return postgresql.UUID(as_uuid=False) if is_pg else sa.String(36)
        if kind == "ulid":
            return sa.String(26)
        if kind == "string":
            return sa.String(self.length or 255)
        if kind == "text":
            return sa.Text()
        if kind == "integer":
            return sa.Integer()
        if kind == "big_integer":
            return sa.BigInteger()
        if kind == "small_integer":
            return sa.SmallInteger()
        if kind == "boolean":
            return sa.Boolean()
        if kind == "float":
            return sa.Float()
        if kind == "decimal":
            return sa.Numeric(
                precision=10 if self.precision is None else self.precision,
                scale=2 if self.scale is None else self.scale,
            )
        if kind == "date":
            return sa.Date()
        if kind == "time":
            return sa.Time()
        if kind in ("datetime", "timestamp"):
            return sa.DateTime(timezone=False)
        if kind == "timestamp_tz":
            return sa.DateTime(timezone=True)
        if kind == "json":
            return sa.JSON()
        if kind == "jsonb":
            return postgresql.JSONB() if is_pg else sa.JSON()
        if kind == "binary":
            return sa.LargeBinary()
        if kind == "vector":
            if not is_pg:
                raise DialectCapabilityError(
                    "vector() columns are only supported on PostgreSQL with pgvector."
                )
            if self.dimensions is None or self.dimensions <= 0:
                raise ValueError(f"Column {self.name!r} requires positive vector dimensions.")
            return VectorType(self.dimensions)
        raise ValueError(f"Unknown column kind: {kind!r}")

    def to_sa_column(self, dialect_name: str) -> sa.Column[Any]:
        col_type = self.compile_type(dialect_name)
        kwargs: dict[str, Any] = {
            "nullable": False if self.is_primary else self.is_nullable,
            "primary_key": self.is_primary,
        }
        if self.is_autoincrement:
            kwargs["autoincrement"] = True
        if self.has_default and self.default_value is not _MISSING:
            kwargs["server_default"] = compile_server_default(self.default_value, dialect_name)
        args: list[Any] = [self.name, col_type]
        if self.generated_expr is not None:
            args.append(sa.Computed(self.generated_expr, persisted=self.generated_stored))
        if self.fk_ref is not None and len(self.fk_ref.columns) == 1:
            fk = self.fk_ref
            target = f"{fk.ref_table}.{fk.ref_columns[0]}"
            args.append(sa.ForeignKey(target, ondelete=fk.on_delete, onupdate=fk.on_update))
        return sa.Column(*args, **kwargs)
