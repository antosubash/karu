"""How SQLite converts the values of a column whose type changes, or refuses to.

SQLite's own ``CAST`` turns ``'abc'`` into 0 and ``'2026-01-01'`` into 2026. So whole numbers and
booleans are copied as they are, which SQLite converts only if nothing is lost, and the rule for the
new type refuses the rest (``ColumnDef.sqlite_check``). Python converts the other types.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time
from typing import Any

import sqlalchemy as sa

from karu.db._decimal import fit, from_number, to_number
from karu.db.errors import DBError
from karu.db.types import to_sqlite_value
from karu.schema.columns import ColumnDef

__all__ = ["converted", "invalid_values"]


def converted(conn: Any, table: str, old: sa.Column[Any], col: ColumnDef, value: Any) -> Any:
    """Return the expression that fills the changed column, after a check of what it gives."""
    kind, new = old.type, col.compile_type("sqlite")
    plain: Any = sa.column(old.name, kind)  # without a table, which "old" lacks until the rebuild
    if col.using is not None:
        kind = sa.types.NullType()
        plain = sa.literal_column(f"({col.using})", kind)
        # Alembic reads the table that the expressions name, and SQL text names none.
        value = sa.case((value.is_(None), plain), else_=plain)
    if (convert := _converter(kind, new, old.type)) is None:
        return _cast(value, kind, new)

    def fitted(given: Any) -> Any:
        try:
            return None if given is None else convert(given)
        except (ValueError, TypeError, ArithmeticError, RecursionError):
            return None

    name = f"karu_change_{col.name}_value"  # "sa.func" drops an underscore at the end
    conn.connection.dbapi_connection.create_function(name, 1, fitted, deterministic=True)
    function = getattr(sa.func, name)
    example = sa.type_coerce(plain, sa.types.NullType())  # its own type may not read it
    invalid = sa.select(example).select_from(sa.table(table)).where(function(plain).is_(None))
    if (found := conn.execute(invalid.where(plain.is_not(None)).limit(1)).first()) is not None:
        raise invalid_values(table, old.name, col.described, f", such as {found[0]!r}")
    return function(value)


def invalid_values(table: str, column: str, kind: str, example: str = "") -> DBError:
    return DBError(
        f"Can't change {table}.{column}: it has values that are not a valid {kind}{example}. "
        "Correct them first, or say how to convert them with change(using=...). "
        "The table was not changed."
    )


def _is_decimal(kind: Any) -> bool:
    return isinstance(kind, sa.Numeric) and not isinstance(kind, sa.Float)


def _cast(value: Any, old: Any, new: Any) -> Any:
    if old._type_affinity is new._type_affinity or not isinstance(new, sa.String | sa.LargeBinary):
        return value
    return sa.cast(value, new)


def _converter(old: Any, new: Any, declared: Any) -> Any:
    """Return the function that converts one value, or raises ``ValueError``.

    ``declared`` is the old type of the column, also if ``using=`` gives values of another type.
    """
    if _is_decimal(new):
        return lambda value: _decimal(value, new)
    if isinstance(new, sa.DateTime):
        keep = isinstance(old, sa.DateTime)  # nothing gets worse, so nothing has to stop
        return lambda value: _moment(value, aware=new.timezone, keep_unreadable=keep)
    if isinstance(new, sa.Date) and not isinstance(old, sa.Date):
        return lambda value: _day(value, drop_time=isinstance(declared, sa.DateTime))
    if isinstance(new, sa.Time) and not isinstance(old, sa.Time):
        return lambda value: time.fromisoformat(value).replace(tzinfo=None).isoformat()
    if isinstance(new, sa.JSON) and not isinstance(old, sa.JSON):
        return _json
    if isinstance(new, sa.String) and _is_decimal(old) and old.scale is not None:
        return lambda value: _digits(value, old.scale)
    if isinstance(new, sa.String) and isinstance(old, sa.Boolean):
        return lambda value: {0: "false", 1: "true"}.get(value, str(value))
    return None


def _decimal(value: Any, new: Any) -> int | float:
    return to_number(fit(value, new.precision, new.scale))  # rounded, as PostgreSQL does


def _digits(value: Any, scale: int) -> str:
    return value if isinstance(value, str) else format(from_number(value, scale), "f")


def _moment(value: Any, *, aware: bool, keep_unreadable: bool) -> Any:
    try:
        moment = datetime.fromisoformat(value)
        moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        if keep_unreadable:
            return value
        raise
    return to_sqlite_value(moment if aware else moment.replace(tzinfo=None))


def _day(value: str, *, drop_time: bool) -> str:
    moment = datetime.fromisoformat(value)
    if moment.time() != time() and not drop_time:
        raise ValueError(f"{value!r} has a time.")
    return moment.date().isoformat()


def _json(value: Any) -> Any:
    def refuse(constant: str) -> None:
        raise ValueError(f"{constant} is not JSON.")

    json.loads(value if isinstance(value, str) else str(value), parse_constant=refuse)
    return value
