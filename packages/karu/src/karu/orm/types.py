"""Column types that store values the way the query builder does."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Self
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import TypeEngine, UserDefinedType

from karu._internal.json import json_value
from karu._internal.scope import current_unit
from karu.crypt._columns import decrypt_text, encrypt_text
from karu.db._decimal import fit, from_number, to_number
from karu.db.types import coerce_dialect_value, to_sqlite_number
from karu.numeric.decimal import parse

__all__ = [
    "EncryptedText",
    "EnumValue",
    "Json",
    "Numeric",
    "SqliteInteger",
    "TimeOfDay",
    "UtcDateTime",
    "Uuid",
]


class _SqliteText(UserDefinedType[str]):
    """Text in a column of the declared type. SQLAlchemy's own SQLite types write other text."""

    cache_ok = True

    def __init__(self, declared: str) -> None:
        self.declared = declared

    def get_col_spec(self, **_kw: Any) -> str:
        return self.declared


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
    python_type = datetime

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(
            _SqliteText("DATETIME") if dialect.name == "sqlite" else sa.DateTime(timezone=True)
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


class Uuid(sa.TypeDecorator[UUID]):
    """A ``uuid.UUID``, as text with dashes on SQLite, where ``sa.Uuid`` leaves the dashes out."""

    impl = sa.Uuid
    cache_ok = True
    python_type = UUID

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(sa.String(36) if dialect.name == "sqlite" else sa.Uuid())

    def process_bind_param(self, value: UUID | str | None, dialect: sa.Dialect) -> Any:
        if value is None:
            return None
        value = value if isinstance(value, UUID) else UUID(value)
        return coerce_dialect_value(value, dialect.name)

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> UUID | None:
        del dialect
        return UUID(value) if isinstance(value, str) else value


class Json(sa.TypeDecorator[Any]):
    """JSON that refuses secrets and stores ``None`` as SQL ``NULL``.

    Use it for the columns that ``json()`` and ``jsonb()`` create. Assign a new value to save a
    change: a change inside the list or dict isn't noticed.
    """

    impl = sa.JSON(none_as_null=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        kind = postgresql.JSONB if dialect.name == "postgresql" else sa.JSON
        return dialect.type_descriptor(kind(none_as_null=True))

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        del dialect
        return json_value(value)


class EnumValue(sa.TypeDecorator[Enum]):
    """An enum, stored as its value, as the query builder does. ``sa.Enum`` stores the name.

    A value that no member has is refused.
    """

    impl = sa.String
    cache_ok = True

    def __init__(self, enum_class: type[Enum] = Enum) -> None:
        super().__init__()
        self.enum_class = enum_class
        self.whole = bool(members := list(enum_class)) and all(
            isinstance(member.value, int) for member in members
        )

    def _resolve_for_python_type(
        self, python_type: type[Any], matched_on: Any, matched_on_flattened: type[Any]
    ) -> Self:
        del matched_on, matched_on_flattened
        return type(self)(python_type)  # SQLAlchemy asks for the class of each annotation

    @property
    def python_type(self) -> type[Enum]:
        return self.enum_class

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(sa.BigInteger() if self.whole else sa.String())

    def coerce_compared_value(self, op: Any, value: Any) -> TypeEngine[Any]:
        del op, value
        return _ComparedEnum(self.enum_class)

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        del dialect
        if value is None:
            return None
        if self.whole and isinstance(value, str):
            value = int(value)  # as a form sends it
        return self.enum_class(value).value

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> Enum | None:
        del dialect
        return None if value is None else self.enum_class(value)


class _ComparedEnum(EnumValue):
    """A pattern, or a value that no member has, is compared as it is, as ``sa.Enum`` does."""

    cache_ok = True

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        try:
            return super().process_bind_param(value, dialect)
        except ValueError:
            if isinstance(value, int if self.whole else str):
                return value
            raise


class SqliteInteger(sa.Integer):
    """A whole number. SQLite itself would store any text in such a column."""

    def bind_processor(self, dialect: sa.Dialect) -> Any:
        del dialect

        def process(value: Any) -> int | None:
            if value is None or isinstance(value, int):
                return value
            number = parse(value)
            if number != number.to_integral_value():
                raise ValueError(f"{value!r} is not a whole number.")
            return int(number)

        return process


def stored(column: Any, value: Any) -> Any:
    """Return what a column holds for ``value``, where that is an enum member."""
    if not isinstance(value, Enum):
        return value
    # SQLAlchemy's Enum stores the name, and EnumValue the value.
    return value.name if isinstance(column.type, sa.Enum) else value.value


class EncryptedText(sa.TypeDecorator[Any]):
    """Text that is encrypted with the app's key before it is stored. It stays out of JSON and logs.

    ``EncryptedText(SecretStr)`` reads it back as a ``SecretStr``.
    """

    impl = sa.Text
    cache_ok = True

    def __init__(self, kind: type[Any] = str) -> None:
        super().__init__()
        self.kind = kind

    def coerce_compared_value(self, op: Any, value: Any) -> TypeEngine[Any]:
        raise TypeError(
            "An encrypted column can't be compared with a value, because each row is encrypted "
            "differently. Store a hash of the value in another column to search for it."
        )

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> str | None:
        del dialect
        return None if value is None else encrypt_text(value, _encrypter(), "of a karu.orm model")

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> Any:
        del dialect
        return None if value is None else self.kind(decrypt_text(value, _encrypter()))


def _encrypter() -> Any:
    unit = current_unit()
    encrypter = None if unit is None else getattr(unit.app, "encrypter", None)
    if encrypter is None:
        raise RuntimeError("Encrypted columns need a running app with an APP_KEY.")
    return encrypter


class Numeric(sa.TypeDecorator[Decimal]):
    """An exact ``Decimal``, rounded to ``scale`` places when it is stored.

    SQLite holds up to 15 digits, and longer ones are refused. PostgreSQL holds all of them.
    Give the digits that the table's column has. Without them, as in ``Mapped[Decimal]``, nothing
    is rounded here: PostgreSQL rounds to its column, and SQLite refuses what doesn't fit.
    """

    impl = sa.Numeric
    cache_ok = True
    python_type = Decimal

    def __init__(self, precision: int | None = None, scale: int | None = None) -> None:
        if precision is None and scale is not None:
            raise ValueError("Numeric(scale=...) also needs the precision.")
        self.precision = precision
        self.scale = 2 if precision is not None and scale is None else scale
        super().__init__(*self._digits)

    @property
    def _digits(self) -> tuple[int, int]:
        """What the column is taken to have, the same as ``decimal()`` in a migration."""
        return (10, 2) if self.precision is None else (self.precision, self.scale or 0)

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(
            _SqliteText("NUMERIC({}, {})".format(*self._digits))
            if dialect.name == "sqlite"
            else sa.Numeric(*self._digits)
        )

    def coerce_compared_value(self, op: Any, value: Any) -> TypeEngine[Any]:
        del op, value
        return _ComparedNumeric(self.precision, self.scale)

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        if dialect.name != "sqlite" or value is None:
            return value
        return to_number(parse(value) if self.precision is None else fit(value, *self._digits))

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> Decimal | None:
        if value is None:
            return None
        return from_number(value, self._digits[1]) if dialect.name == "sqlite" else parse(value)


class _ComparedNumeric(Numeric):
    """The other side of a comparison or calculation, which isn't rounded to the column."""

    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        if dialect.name == "sqlite":
            return super().load_dialect_impl(dialect)
        return dialect.type_descriptor(sa.Numeric())

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        if dialect.name == "sqlite" and isinstance(value, Decimal):
            return to_sqlite_number(value)
        return value


class TimeOfDay(sa.TypeDecorator[time]):
    """A ``datetime.time``, written on SQLite as the query builder writes it."""

    impl = sa.Time
    cache_ok = True
    python_type = time

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(
            _SqliteText("TIME") if dialect.name == "sqlite" else sa.Time()
        )

    def process_bind_param(self, value: time | None, dialect: sa.Dialect) -> Any:
        return None if value is None else coerce_dialect_value(value, dialect.name)

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> time | None:
        del dialect
        return time.fromisoformat(value) if isinstance(value, str) else value
