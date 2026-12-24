"""Column types that store values the way the query builder does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.types import TypeEngine, UserDefinedType

from karu.db.types import coerce_dialect_value

__all__ = ["UtcDateTime"]


class _SqliteDateTime(UserDefinedType[str]):
    """Text in a ``DATETIME`` column. SQLAlchemy's own type for SQLite drops the time zone."""

    cache_ok = True

    def get_col_spec(self, **_kw: Any) -> str:
        return "DATETIME"


class _Duration(sa.TypeDecorator[timedelta]):
    impl = sa.Interval
    cache_ok = True

    def process_bind_param(self, value: timedelta | None, dialect: sa.Dialect) -> timedelta | None:
        if dialect.name == "sqlite":
            raise ValueError("SQLite can't add a timedelta to a column. Change the other side.")
        return value


class UtcDateTime(sa.TypeDecorator[datetime]):
    """A moment in time, always read as UTC.

    Use it for the columns that ``timestamps_tz()`` and ``timestamp_tz()`` create.
    """

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(
            _SqliteDateTime() if dialect.name == "sqlite" else sa.DateTime(timezone=True)
        )

    def coerce_compared_value(self, op: Any, value: Any) -> TypeEngine[Any]:
        if isinstance(value, timedelta):
            return _Duration()
        return super().coerce_compared_value(op, value)

    def process_bind_param(self, value: datetime | None, dialect: sa.Dialect) -> Any:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(f"{value!r} has no time zone. Use karu.dates.now() or set tzinfo.")
        return coerce_dialect_value(value, dialect.name)

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> datetime | None:
        del dialect
        if value is None:
            return None
        moment = datetime.fromisoformat(value) if isinstance(value, str) else value
        # SQLite's CURRENT_TIMESTAMP is UTC and doesn't say so.
        return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
