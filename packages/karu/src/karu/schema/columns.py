"""Schema column, index, foreign key, and check constraint definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from karu.db._decimal import fit, to_number
from karu.db.dialect import VectorType, validate_identifier
from karu.db.errors import DialectCapabilityError
from karu.db.types import coerce_dialect_value
from karu.strings.inflect import plural, singular

__all__ = [
    "CheckDef",
    "ColumnDef",
    "ForeignKeyDef",
    "IndexDef",
    "VectorType",
    "escape_colons",
    "sql_text",
]

_MISSING: Any = object()


def escape_colons(sql: str) -> str:
    return sql.replace(":", "\\:")


def sql_text(sql: str) -> sa.TextClause:
    """Return SQL that is sent as written: ``:name`` in it is no bind parameter."""
    return sa.text(escape_colons(sql))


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
    default_value: Any = field(default=_MISSING)
    using: str | None = None
    is_unique: bool = False
    unique_name: str | None = None
    is_indexed: bool = False
    index_name: str | None = None
    is_primary: bool = False
    is_autoincrement: bool = False
    is_change: bool = False
    generated_expr: str | None = None
    generated_stored: bool = True
    fk_ref: ForeignKeyDef | None = None

    @property
    def has_default(self) -> bool:
        return self.default_value is not _MISSING

    def nullable(self, flag: bool = True) -> ColumnDef:
        self.is_nullable = bool(flag)
        return self

    def default(self, value: Any) -> ColumnDef:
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

    def change(self, *, using: str | None = None) -> ColumnDef:
        """Change an existing column to this definition.

        ``using`` is the SQL that gives the new value of each row, such as ``"trim(price)"``.
        Without it, a value that doesn't fit the new type stops the migration.
        """
        self.is_change = True
        self.using = using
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
            table = stem if plural(singular(stem)) == stem else plural(stem)
        return self.references(table, column, on_delete=on_delete, on_update=on_update)

    def sqlite_check(self) -> CheckDef | None:
        """Return the rule that makes SQLite refuse what doesn't fit the type, as PostgreSQL does.

        SQLite stores any value in any column. These rules cover raw SQL, too.
        """
        if self.is_autoincrement or self.generated_expr is not None:
            return None
        col, rule = f'"{self.name}"', ""
        if self.kind in ("integer", "big_integer", "small_integer"):
            kind, rule = "integer", f"typeof({col}) IN ('integer', 'null')"
        elif self.kind == "boolean":
            kind, rule = "boolean", f"{col} IN (0, 1)"
        elif self.kind == "float":
            kind, rule = "float", f"typeof({col}) IN ('integer', 'real', 'null')"
        elif self.kind == "decimal":
            precision, scale = self.digits
            kind = f"decimal_{precision}_{scale}"
            rule = (
                f"(typeof({col}) IN ('integer', 'null') OR "
                f"(typeof({col}) = 'real' AND {col} = round({col}, {scale}))) "
                f"AND abs({col}) < 1e{precision - scale}"
            )
        elif self.kind == "string":
            kind, rule = f"string_{self.max_length}", f"length({col}) <= {self.max_length}"
        return CheckDef(rule, f"karu_{self.name}_is_{kind}") if rule else None

    @property
    def max_length(self) -> int:
        """How many characters a string has at most."""
        return self.length or 255

    @property
    def described(self) -> str:
        """The type as messages name it, such as ``decimal(10, 2)``."""
        if self.kind == "decimal":
            return f"decimal({', '.join(map(str, self.digits))})"
        return f"string({self.max_length})" if self.kind == "string" else self.kind

    @property
    def digits(self) -> tuple[int, int]:
        """The precision and scale of a decimal."""
        return (
            10 if self.precision is None else self.precision,
            2 if self.scale is None else self.scale,
        )

    def server_default(self, dialect_name: str) -> sa.ColumnElement[Any] | None:
        """Return the default as a literal, as a query would send it."""
        value = self.default_value
        if isinstance(value, Enum):
            value = value.value
        if self.kind == "decimal" and value is not None:
            value = fit(value, *self.digits)  # as an insert would round it
            if dialect_name == "sqlite":
                to_number(value)
        value = coerce_dialect_value(value, dialect_name)
        return None if value is None else sa.literal(value)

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
            return sa.String(self.max_length)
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
            return sa.Numeric(*self.digits)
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

    def to_sa_column(self, dialect_name: str, *, fk_name: str | None = None) -> sa.Column[Any]:
        col_type = self.compile_type(dialect_name)
        kwargs: dict[str, Any] = {
            "nullable": False if self.is_primary else self.is_nullable,
            "primary_key": self.is_primary,
        }
        if self.is_autoincrement:
            kwargs["autoincrement"] = True
        if self.has_default:
            kwargs["server_default"] = self.server_default(dialect_name)
        args: list[Any] = [self.name, col_type]
        if self.generated_expr is not None:
            args.append(sa.Computed(sql_text(self.generated_expr), persisted=self.generated_stored))
        if self.fk_ref is not None and len(self.fk_ref.columns) == 1:
            fk = self.fk_ref
            target = f"{fk.ref_table}.{fk.ref_columns[0]}"
            args.append(
                sa.ForeignKey(target, name=fk_name, ondelete=fk.on_delete, onupdate=fk.on_update)
            )
        return sa.Column(*args, **kwargs)
