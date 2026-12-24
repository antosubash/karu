"""Keyset cursor encoding, scroll metadata, and bidirectional cursor pagination."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass, is_dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from karu._internal.errors import BadRequestError
from karu._internal.json import decode_json, encode_json

__all__ = [
    "Cursor",
    "CursorPaginator",
    "InvalidCursorError",
    "ScrollMetadata",
    "cursor_paginate_query",
]


class InvalidCursorError(BadRequestError, ValueError):
    """The cursor in the request is damaged, made up, or belongs to another list (400)."""


# Values that JSON has no type for, as (tag, type, to text, from text). ``datetime`` comes before
# ``date``, its base class.
_TAGGED_TYPES: tuple[tuple[str, type[Any], Callable[[Any], str], Callable[[str], Any]], ...] = (
    ("dt", datetime, datetime.isoformat, datetime.fromisoformat),
    ("d", date, date.isoformat, date.fromisoformat),
    ("t", time, time.isoformat, time.fromisoformat),
    ("dec", Decimal, lambda value: format(value, "f"), Decimal),
    ("uuid", UUID, str, UUID),
    ("bytes", bytes, bytes.hex, bytes.fromhex),
    (
        "td",
        timedelta,
        lambda value: str(value // timedelta(microseconds=1)),
        lambda text: timedelta(microseconds=int(text)),
    ),
)
_MAX_INT = 2**63 - 1


def _is_plain(value: Any) -> bool:
    """Return True for a value that JSON and every database column can carry as it is."""
    if isinstance(value, int):
        return -_MAX_INT - 1 <= value <= _MAX_INT
    return value is None or isinstance(value, (str, float))


def _encode_cursor_value(value: Any) -> Any:
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError(f"Cannot encode non-finite Decimal cursor value: {value!r}.")
    for tag, cls, to_text, _ in _TAGGED_TYPES:
        if isinstance(value, cls):
            return {"__t": tag, "v": to_text(value)}
    if not _is_plain(value):
        raise ValueError(f"Cannot paginate by a column of type {type(value).__name__}.")
    return value


def _decode_cursor_value(raw: Any) -> Any:
    if _is_plain(raw):
        return raw
    if isinstance(raw, dict) and set(raw) == {"__t", "v"} and isinstance(raw["v"], str):
        for tag, _, _, from_text in _TAGGED_TYPES:
            if tag == raw["__t"]:
                try:
                    value = from_text(raw["v"])
                except (ValueError, ArithmeticError) as exc:
                    raise InvalidCursorError("Malformed cursor value.") from exc
                if not isinstance(value, Decimal) or value.is_finite():
                    return value
    raise InvalidCursorError("Malformed cursor value.")


@dataclass(frozen=True, slots=True)
class Cursor:
    """Opaque URL-safe cursor encoding keyset boundary values and direction."""

    values: tuple[Any, ...]
    points_to_next: bool = True

    def encode(self) -> str:
        encoded_vals = [_encode_cursor_value(v) for v in self.values]
        payload = encode_json({"v": encoded_vals, "n": self.points_to_next})
        return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")

    @classmethod
    def decode(cls, raw: str) -> Cursor:
        if not isinstance(raw, str) or not raw:
            raise InvalidCursorError("Cursor must be a non-empty string.")
        if len(raw) % 4 == 1:
            raise InvalidCursorError("Invalid cursor encoding.")
        padded = raw + "=" * (-len(raw) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
            if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != raw.rstrip("="):
                raise ValueError("Invalid cursor encoding.")
            payload = decode_json(decoded)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
            raise InvalidCursorError("Invalid cursor encoding.") from exc
        if not isinstance(payload, dict) or set(payload.keys()) != {"v", "n"}:
            raise InvalidCursorError("Malformed cursor payload.")
        vals = payload["v"]
        points_to_next = payload["n"]
        if not isinstance(vals, list) or not vals or not isinstance(points_to_next, bool):
            raise InvalidCursorError("Malformed cursor payload.")
        return cls(
            values=tuple(_decode_cursor_value(v) for v in vals),
            points_to_next=points_to_next,
        )


@dataclass(frozen=True, slots=True)
class ScrollMetadata:
    """Cursor metadata formatted for infinite-scroll UI clients."""

    page_name: str
    previous_page: str | None
    next_page: str | None
    current_page: str | None


@dataclass(slots=True)
class CursorPaginator[T]:
    """Keyset-paginated slice with opaque forward and backward cursors."""

    items: list[T]
    per_page: int
    next_cursor: str | None
    prev_cursor: str | None
    has_more: bool

    def scroll_metadata(
        self,
        page_name: str = "cursor",
        *,
        current_cursor: str | None = None,
    ) -> ScrollMetadata:
        return ScrollMetadata(
            page_name=page_name,
            previous_page=self.prev_cursor,
            next_page=self.next_cursor,
            current_page=current_cursor,
        )

    def map[U](self, fn: Callable[[T], U]) -> CursorPaginator[U]:
        return CursorPaginator(
            items=[fn(item) for item in self.items],
            per_page=self.per_page,
            next_cursor=self.next_cursor,
            prev_cursor=self.prev_cursor,
            has_more=self.has_more,
        )

    def __karu_json__(self) -> dict[str, Any]:
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.items),
            "per_page": self.per_page,
            "next_cursor": self.next_cursor,
            "prev_cursor": self.prev_cursor,
            "has_more": self.has_more,
        }


def _clear_orders(query: Any) -> Any:
    """Clear existing ORDER BY clauses for deterministic cursor pagination order."""
    orders = getattr(query, "orders", None)
    if not isinstance(orders, tuple) or not is_dataclass(query) or not orders:
        return query
    return replace(query, orders=())


def _rows_after(
    order_column: str, tie_breaker: str | None, values: tuple[Any, ...], sort_dir: str
) -> Callable[[Callable[[str], Any], Any], Any]:
    """Build the condition for the rows that come after ``values`` in the sort order.

    NULLs need their own branches: SQLite sorts them before every value and PostgreSQL after,
    and no row compares as greater or smaller than NULL.
    """

    def _build(column: Callable[[str], Any], dialect: Any) -> Any:
        import sqlalchemy as sa

        from karu.db.query_clauses import coerce_dialect_value

        def _bind(value: Any) -> Any:
            # An untyped parameter takes the column's type, which an enum column needs.
            bound = coerce_dialect_value(value, dialect.name)
            return sa.literal(bound, sa.types.NullType()) if isinstance(bound, str) else bound

        def _beyond(name: str, value: Any) -> Any:
            col = column(name)
            return col > _bind(value) if sort_dir == "asc" else col < _bind(value)

        col, value = column(order_column), values[0]
        nulls_last = (dialect.name == "sqlite") == (sort_dir == "desc")
        tied = sa.false() if tie_breaker is None else _beyond(tie_breaker, values[1])
        if value is None:
            later = sa.false() if nulls_last else col.is_not(None)
            return sa.or_(later, sa.and_(col.is_(None), tied))
        later = _beyond(order_column, value)
        if nulls_last:
            later = sa.or_(later, col.is_(None))
        return sa.or_(later, sa.and_(col == _bind(value), tied))

    return _build


async def cursor_paginate_query[T](
    query: Any,
    *,
    order_column: str = "id",
    direction: str = "asc",
    cursor: str | Cursor | None = None,
    per_page: int = 15,
    tie_breaker: str | None = "id",
    mapper: Callable[[dict[str, Any]], T] | None = None,
) -> CursorPaginator[Any]:
    """Paginate query forward or backward using composite keyset comparison on order_column."""
    if isinstance(per_page, bool) or per_page < 1:
        raise ValueError(f"per_page must be an integer >= 1, got {per_page!r}.")
    norm_dir = direction.strip().lower()
    if norm_dir not in {"asc", "desc"}:
        raise ValueError(f"Invalid cursor sort direction: {direction!r}.")

    from karu.db.dialect import validate_identifier

    validate_identifier(order_column)
    col_key = order_column.split(".")[-1]
    tie_key = tie_breaker.split(".")[-1] if tie_breaker is not None else None
    if tie_key == col_key:
        tie_breaker = tie_key = None
    if tie_breaker is not None:
        validate_identifier(tie_breaker)

    parsed: Cursor | None
    if cursor is None:
        parsed = None
    elif isinstance(cursor, str):
        parsed = Cursor.decode(cursor)
    else:
        parsed = cursor

    if parsed is not None and len(parsed.values) != (1 if tie_breaker is None else 2):
        raise InvalidCursorError("The cursor doesn't fit this list's sort column and tie-breaker.")

    is_prev = parsed is not None and not parsed.points_to_next
    sort_dir = ("desc" if norm_dir == "asc" else "asc") if is_prev else norm_dir
    q = _clear_orders(query)
    if parsed is not None:
        after = _rows_after(order_column, tie_breaker, parsed.values, sort_dir)
        q = q.where_expr(after)
    q = q.order_by(order_column, sort_dir)
    if tie_breaker is not None:
        q = q.order_by(tie_breaker, sort_dir)
    rows = await q.limit(per_page + 1).get()

    extra = len(rows) > per_page
    page_rows = list(rows[:per_page])
    if is_prev:
        page_rows.reverse()

    if not page_rows:
        return CursorPaginator(
            items=[],
            per_page=per_page,
            next_cursor=None,
            prev_cursor=None,
            has_more=False,
        )

    if is_prev:
        has_prev = extra
        has_next = True
    else:
        has_prev = parsed is not None
        has_next = extra

    def _vals(row: dict[str, Any]) -> tuple[Any, ...]:
        if tie_key is not None:
            return (row[col_key], row[tie_key])
        return (row[col_key],)

    prev_cursor = (
        Cursor(values=_vals(page_rows[0]), points_to_next=False).encode() if has_prev else None
    )
    next_cursor = (
        Cursor(values=_vals(page_rows[-1]), points_to_next=True).encode() if has_next else None
    )
    items = [mapper(row) for row in page_rows] if mapper is not None else page_rows
    return CursorPaginator(
        items=items,
        per_page=per_page,
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=has_next,
    )
