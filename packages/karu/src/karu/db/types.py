"""Core value types, observers, query events, and payload extraction for karu.db."""

from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as time_of_day
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import MISSING

from karu._internal.json import decode_json, encode_json_str

__all__ = [
    "JSON",
    "BaseTransactionObserver",
    "ExecResult",
    "QueryEvent",
    "QueryListener",
    "RawExpr",
    "TransactionObserver",
    "Vector",
    "coerce_dialect_value",
    "emit_query_event",
    "raw",
    "to_db_value",
    "to_sqlite_number",
    "to_sqlite_value",
    "values",
]


@dataclass(frozen=True, slots=True)
class ExecResult:
    """Result returned by write statements (INSERT, UPDATE, DELETE, raw exec).

    ``rowcount`` is the number of rows the statement affected: ``ON CONFLICT DO NOTHING`` counts
    only the rows it inserted, and ``DO UPDATE`` those it inserted or updated. ``rows`` holds what
    ``returning=`` asked for. ``lastrowid`` is only known on SQLite, after writing one row.
    """

    rowcount: int
    lastrowid: Any = None
    rows: tuple[dict[str, Any], ...] = ()


class JSON[T]:
    """Typed wrapper serializing values through Karu's secret-safe JSON codec."""

    __slots__ = ("value",)

    def __init__(self, value: T) -> None:
        self.value = value

    def to_db_value(self) -> str:
        """Encode the wrapped value as a JSON string, failing closed on secrets."""
        return encode_json_str(self.value)

    @classmethod
    def from_db_value(cls, raw: Any) -> JSON[Any]:
        """Decode a DB JSON value (already-parsed Python object or JSON text/bytes)."""
        if raw is None or isinstance(raw, (dict, list, bool, int, float)):
            return cls(raw)
        if isinstance(raw, (str, bytes)):
            return cls(decode_json(raw))
        return cls(raw)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, JSON):
            return self.value == other.value
        return NotImplemented

    def __repr__(self) -> str:
        return f"JSON({self.value!r})"


@dataclass(frozen=True, slots=True)
class Vector:
    """Immutable finite float vector for pgvector-compatible columns."""

    values: tuple[float, ...]

    def __post_init__(self) -> None:
        coerced = tuple(float(v) for v in self.values)
        if not coerced:
            raise ValueError("Vector must contain at least one element.")
        for v in coerced:
            if not math.isfinite(v):
                raise ValueError(f"Vector element must be finite, got {v!r}.")
        object.__setattr__(self, "values", coerced)

    @property
    def dimensions(self) -> int:
        return len(self.values)

    def to_pg_literal(self) -> str:
        """Format vector as pgvector text literal '[x,y,z]'."""
        return f"[{','.join(repr(v) for v in self.values)}]"

    def __karu_json__(self) -> list[float]:
        return list(self.values)

    @classmethod
    def parse(cls, raw_val: str | Sequence[float] | Vector) -> Vector:
        """Parse a Vector from a pgvector literal string, sequence, or Vector."""
        if isinstance(raw_val, Vector):
            return raw_val
        if isinstance(raw_val, str):
            text = raw_val.strip()
            if not (text.startswith("[") and text.endswith("]")):
                raise ValueError(f"Invalid vector literal: {raw_val!r}")
            inner = text[1:-1].strip()
            if not inner:
                raise ValueError("Vector must contain at least one element.")
            return cls(tuple(float(part.strip()) for part in inner.split(",")))
        return cls(tuple(raw_val))


@dataclass(frozen=True, slots=True)
class RawExpr:
    """Explicit raw SQL snippet with bound parameters."""

    sql: str
    params: dict[str, Any] = field(default_factory=dict)


def raw(sql: str, params: Mapping[str, Any] | None = None) -> RawExpr:
    """Create a RawExpr for explicit raw SQL clauses or expressions."""
    return RawExpr(sql=sql, params=dict(params) if params is not None else {})


@dataclass(frozen=True, slots=True)
class QueryEvent:
    """Telemetry payload emitted to registered QueryListener callbacks."""

    sql: str
    params: Any
    duration_ms: float
    dialect: str
    is_write: bool
    is_replica: bool
    error: str | None = None


type QueryListener = Callable[[QueryEvent], Any]


def emit_query_event(
    listeners: Sequence[QueryListener],
    sql: Any,
    params: Any,
    start: float,
    dialect: str,
    *,
    is_write: bool,
    is_replica: bool,
    error: str | None = None,
) -> None:
    if not listeners:
        return
    ms = (time.perf_counter() - start) * 1000.0
    evt = QueryEvent(str(sql), params, ms, dialect, is_write, is_replica, error)
    for listener in tuple(listeners):
        listener(evt)


@runtime_checkable
class TransactionObserver(Protocol):
    """Lifecycle hooks notified on transaction commit, rollback, and savepoints."""

    def on_commit(self) -> Any: ...

    def on_rollback(self) -> Any: ...

    def on_savepoint(self) -> Any: ...

    def on_release(self) -> Any: ...


class BaseTransactionObserver:
    """Default no-op TransactionObserver base class for selective overriding."""

    def on_commit(self) -> None:
        return None

    def on_rollback(self) -> None:
        return None

    def on_savepoint(self) -> None:
        return None

    def on_release(self) -> None:
        return None


def to_db_value(val: Any) -> Any:
    """Encode ``JSON`` and ``Vector`` wrappers as the text the database reads.

    A moment becomes UTC. One outside the years 1 to 9999 there raises an ``OverflowError``:
    PostgreSQL would store it, but Python could never read the row again.
    """
    if isinstance(val, JSON):
        return val.to_db_value()
    if isinstance(val, Vector):
        return val.to_pg_literal()
    if isinstance(val, datetime) and val.tzinfo is not None:
        return val.astimezone(UTC)
    return val


def to_sqlite_value(val: Any) -> Any:
    """Return dates, times, Decimals and UUIDs as the text SQLite stores and compares them as.

    Datetimes with a time zone become UTC, so that the text sorts correctly.
    """
    if isinstance(val, datetime) and val.tzinfo is not None:
        val = val.astimezone(UTC)
    if isinstance(val, (datetime, date, time_of_day)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return format(_finite(val), "f")
    return str(val) if isinstance(val, UUID) else val


def to_sqlite_number(val: Decimal) -> int | float:
    """Return the nearest number that SQLite holds, to calculate and compare with.

    SQLite turns text into a number for a column, but not for an expression such as ``sum(price)``.
    A whole number is a float too, because SQLite drops the fraction of ``5 / 2``. Only one that a
    float would round becomes an ``int``, which SQLite keeps up to 64 bits.
    """
    number = float(_finite(val))
    if number != val and val.adjusted() < 19 and val == val.to_integral_value():
        return int(val) if abs(val) < 2**63 else number
    return number


def _finite(val: Decimal) -> Decimal:
    if not val.is_finite():
        raise ValueError(f"Cannot bind non-finite Decimal {val!r} to SQLite.")
    return val


def coerce_dialect_value(val: Any, dialect_name: str) -> Any:
    """Return ``val`` as the database compares it."""
    return to_sqlite_value(val) if dialect_name == "sqlite" else val


def values(obj: Any) -> dict[str, Any]:
    """Extract column-value pairs from a mapping or dataclass instance.

    Skips ``_karu_*`` internal dataclass fields, omits values that are
    Pydantic's ``MISSING``, encodes ``JSON`` via Karu's secret-safe codec, and
    formats ``Vector`` literals.
    """
    raw_items: list[tuple[str, Any]]
    if isinstance(obj, Mapping):
        raw_items = [(str(k), v) for k, v in obj.items()]
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        raw_items = [
            (f.name, getattr(obj, f.name))
            for f in dataclasses.fields(obj)
            if not f.name.startswith("_karu_")
        ]
    else:
        raise TypeError(f"Expected a mapping or dataclass instance, got {type(obj).__name__}.")

    out: dict[str, Any] = {}
    for key, val in raw_items:
        if val is MISSING:
            continue
        out[key] = to_db_value(val)
    return out
