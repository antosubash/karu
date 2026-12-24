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
from karu.db.types import coerce_dialect_value, to_sqlite_number
from karu.numeric.decimal import from_db as decimal_from_db

__all__ = ["EncryptedText", "EnumValue", "Json", "Numeric", "TimeOfDay", "UtcDateTime", "Uuid"]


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
    """An enum, stored as its value, as the query builder does. ``sa.Enum`` stores the name."""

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

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        del dialect
        if value is None:
            return None
        if self.whole and isinstance(value, str):
            value = int(value)  # as a form sends it
        try:
            return self.enum_class(value).value
        except ValueError:
            # A pattern, or a value that no member has, is compared as it is, as sa.Enum does.
            if isinstance(value, int if self.whole else str):
                return value
            raise

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> Enum | None:
        del dialect
        return None if value is None else self.enum_class(value)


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
    """A ``Decimal``. ``sa.Numeric`` warns on SQLite, which has no exact numbers.

    SQLite keeps about 15 digits. PostgreSQL keeps all of them.
    """

    impl = sa.Numeric
    cache_ok = True
    python_type = Decimal

    def __init__(self, precision: int = 10, scale: int = 2) -> None:
        super().__init__(precision, scale)
        self.precision = precision
        self.scale = scale

    def load_dialect_impl(self, dialect: sa.Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(
            _SqliteText(f"NUMERIC({self.precision}, {self.scale})")
            if dialect.name == "sqlite"
            else sa.Numeric(self.precision, self.scale)
        )

    def process_bind_param(self, value: Decimal | None, dialect: sa.Dialect) -> Any:
        if dialect.name != "sqlite" or not isinstance(value, Decimal):
            return value
        number = to_sqlite_number(value)  # text would be larger than any sum() or product
        if number != value and value.copy_abs() < 2**63 and value == value.to_integral_value():
            return int(value)  # SQLite keeps whole numbers of 64 bits, which a float rounds
        return number

    def process_result_value(self, value: Any, dialect: sa.Dialect) -> Decimal | None:
        del dialect
        return None if value is None else decimal_from_db(value)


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
