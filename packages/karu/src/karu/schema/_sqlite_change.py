"""How SQLite converts the values of a column whose type changes, or refuses to.

SQLite's own ``CAST`` turns ``'abc'`` into 0 and ``'2026-01-01'`` into 2026. So numbers are copied
as they are, which SQLite converts only if nothing is lost, and the rule for the new type refuses
the rest (``ColumnDef.sqlite_check``). Dates and JSON have no such rule, and are checked here.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import sqlalchemy as sa

from karu.db.errors import DBError
from karu.schema.columns import ColumnDef

__all__ = ["converted", "invalid_values"]

_DAY = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"


class _Conversion(NamedTuple):
    value: Any
    is_valid: Any = None


def converted(conn: Any, table: str, old: sa.Column[Any], col: ColumnDef, value: Any) -> Any:
    """Return the expression that fills the changed column, after a check of what it gives."""
    kind, new = old.type, col.compile_type("sqlite")
    plain: Any = sa.column(old.name, kind)  # without a table, which "old" lacks until the rebuild
    if col.using is not None:
        plain = sa.literal_column(f"({col.using})")
        # Alembic reads the table that the expressions name, and SQL text names none.
        value = sa.case((value.is_(None), plain), else_=plain)
        kind = sa.types.NullType()
    if (is_valid := _convert(plain, kind, new).is_valid) is not None:
        is_invalid = sa.not_(sa.func.coalesce(is_valid, sa.false()))
        rows = sa.select(plain).select_from(sa.table(table)).where(plain.is_not(None), is_invalid)
        if (found := conn.execute(rows.limit(1)).first()) is not None:
            raise invalid_values(table, old.name, col.kind, f", such as {found[0]!r}")
    return _convert(value, kind, new).value


def invalid_values(table: str, column: str, kind: str, example: str = "") -> DBError:
    return DBError(
        f"Can't change {table}.{column}: it has values that are not a valid {kind}{example}. "
        "Correct them first, or say how to convert them with change(using=...). "
        "The table was not changed."
    )


def _convert(value: Any, old: Any, new: Any) -> _Conversion:
    if isinstance(new, sa.Numeric) and not isinstance(new, sa.Float):
        is_number = sa.func.typeof(value).in_(["integer", "real"])
        # PostgreSQL rounds the numbers, too.
        return _Conversion(
            sa.case((is_number, sa.func.decimal_round(value, new.scale)), else_=value)
        )
    if old._type_affinity is new._type_affinity:
        return _Conversion(value)
    if isinstance(new, sa.String):
        return _Conversion(_as_text(value, old, new))
    if isinstance(new, sa.JSON):
        return _Conversion(value, sa.func.json_valid(value) == 1)
    if isinstance(new, sa.Date | sa.DateTime):
        day = sa.func.substr(value, 1, 10)
        is_date = sa.and_(value.op("GLOB")(f"{_DAY}*"), sa.func.date(day) == day)
        is_date = sa.and_(is_date, sa.func.datetime(value).is_not(None))
        if isinstance(new, sa.Date):
            return _Conversion(day, is_date)
        midnight = day.concat("T00:00:00+00:00" if new.timezone else "T00:00:00")
        moment = sa.func.replace(value, " ", "T")
        return _Conversion(sa.case((sa.func.length(value) == 10, midnight), else_=moment), is_date)
    if isinstance(new, sa.Time):
        is_time = sa.and_(value.op("GLOB")("[0-9][0-9]:[0-9][0-9]*"), sa.func.time(value) != "")
        return _Conversion(value, is_time)
    return _Conversion(value)


def _as_text(value: Any, old: Any, new: Any) -> Any:
    text = sa.cast(value, new)
    if isinstance(old, sa.Boolean):
        return sa.case(
            (value == sa.text("1"), "true"), (value == sa.text("0"), "false"), else_=text
        )
    if isinstance(old, sa.Numeric) and not isinstance(old, sa.Float) and old.scale is not None:
        is_number = sa.func.typeof(value).in_(["integer", "real"])
        return sa.case((is_number, sa.func.printf(f"%.{old.scale}f", value)), else_=text)
    return text
