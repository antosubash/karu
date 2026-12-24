"""Keyset cursor encoding, scroll metadata, and bidirectional cursor pagination."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from karu._internal.errors import BadRequestError
from karu._internal.json import decode_json, encode_json

if TYPE_CHECKING:
    from karu.db.query_clauses import SelectAlias

__all__ = [
    "Cursor",
    "CursorPaginator",
    "InvalidCursorError",
    "ScrollMetadata",
    "cursor_paginate_query",
]


class InvalidCursorError(BadRequestError, ValueError):
    """The cursor in the request is damaged, made up, or belongs to another list (400)."""


def _plain_decimal(text: str) -> Decimal:
    """Read what ``encode`` writes. An exponent could stand for gigabytes of digits."""
    if "e" in text.lower():
        raise ValueError("Unexpected exponent in a cursor.")
    return Decimal(text)


def _is_type_mismatch(exc: Any) -> bool:
    """Return True if the database refused a cursor's value because of the column's type."""
    from karu.db.errors import is_unusable_value

    sqlstate = getattr(getattr(exc.__cause__, "orig", None), "sqlstate", None)
    return is_unusable_value(exc) or sqlstate in ("42804", "42883")


# Values that JSON has no type for, as (tag, type, to text, from text). ``datetime`` comes before
# ``date``, its base class.
_TAGGED_TYPES: tuple[tuple[str, type[Any], Callable[[Any], str], Callable[[str], Any]], ...] = (
    ("dt", datetime, datetime.isoformat, datetime.fromisoformat),
    ("d", date, date.isoformat, date.fromisoformat),
    ("t", time, time.isoformat, time.fromisoformat),
    ("dec", Decimal, lambda value: format(value, "f"), _plain_decimal),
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
        padded = raw + "=" * (-len(raw) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
            if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != raw.rstrip("="):
                raise ValueError("Invalid cursor encoding.")
            payload = decode_json(decoded)
        except (ValueError, TypeError) as exc:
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
    """Where a page sits among its pages, for infinite-scroll UI clients."""

    page_name: str
    previous_page: str | int | None
    next_page: str | int | None
    current_page: str | int | None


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


def _rows_after(
    columns: tuple[str, ...],
    values: tuple[Any, ...],
    sort_dir: str,
    *,
    aliases: Mapping[str, SelectAlias],
    last_is_unique: bool,
) -> Callable[[Callable[[str], Any], Any], Any]:
    """Build the condition for the rows that come after ``values`` in the sort order.

    NULLs need their own branches: SQLite sorts them before every value and PostgreSQL after,
    and no row compares as greater or smaller than NULL. A unique column has none.
    """

    def _build(column: Callable[[str], Any], dialect: Any) -> Any:
        import sqlalchemy as sa

        from karu.db.query_clauses import bind_value, raw_condition

        nulls_last = (dialect.name == "sqlite") == (sort_dir == "desc")

        def _left(name: str) -> Any:  # an alias can't be used in WHERE, only what it stands for
            return raw_condition(aliases[name].expr) if name in aliases else column(name)

        def _bind(name: str, value: Any) -> Any:
            if dialect.name == "sqlite" and isinstance(value, timedelta):
                raise InvalidCursorError("SQLite has no columns for a time interval.")
            return bind_value(value, raw=name in aliases)

        def _beyond(name: str, value: Any, *, nullable: bool) -> Any:
            col = _left(name)
            if value is None:
                return sa.false() if nulls_last else col.is_not(None)
            bound = _bind(name, value)
            later = col > bound if sort_dir == "asc" else col < bound
            return sa.or_(later, col.is_(None)) if nullable and nulls_last else later

        first, *rest = columns
        after = _beyond(first, values[0], nullable=bool(rest) or not last_is_unique)
        if not rest:
            return after
        col = _left(first)
        same = col.is_(None) if values[0] is None else col == _bind(first, values[0])
        after = sa.or_(after, sa.and_(same, _beyond(rest[0], values[1], nullable=False)))
        if values[0] is None or nulls_last:
            return after
        # Follows from the rest, but without it the database can't seek in an index.
        bound = _bind(first, values[0])
        start = col >= bound if sort_dir == "asc" else col <= bound
        return sa.and_(start, after)

    return _build


def _select_keys(
    query: Any, columns: tuple[str, ...], aliases: Mapping[str, SelectAlias]
) -> tuple[Any, tuple[str, ...]]:
    """Return the query, and the row keys that hold the values of ``columns``.

    On a join, the row's ``id`` may be another table's, so the values get names of their own.
    """
    if not query.joins or query.unions:
        return query, tuple(map(_row_key, columns))
    keys = tuple(
        name if name in aliases else f"_cursor_{index}" for index, name in enumerate(columns)
    )
    from karu.db.types import RawExpr, raw

    extra: list[RawExpr] = []
    for column, key in zip(columns, keys, strict=True):
        if column in aliases:
            continue
        full = column if "." in column else f"{query.table_name}.{column}"
        selected = {column, full, "*", f"{full.rpartition('.')[0]}.*"}
        if query._distinct and query.columns and selected.isdisjoint(map(str, query.columns)):
            raise ValueError(
                f"A distinct() query must select {full!r} to be sorted by it. "
                "Pass tie_breaker=None if the sort column has no repeated values."
            )
        quoted = ".".join(f'"{part}"' for part in full.split("."))
        extra.append(raw(f'{quoted} AS "{key}"'))
    return replace(query, columns=(*(query.columns or ("*",)), *extra)), keys


def _row_key(column: str) -> str:
    """Return the key of a possibly qualified column in a result row."""
    return column.split(".")[-1]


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
    from karu.db.errors import DBError
    from karu.db.query_clauses import select_aliases

    if isinstance(per_page, bool) or per_page < 1:
        raise ValueError(f"per_page must be an integer >= 1, got {per_page!r}.")
    norm_dir = direction.strip().lower()
    if norm_dir not in {"asc", "desc"}:
        raise ValueError(f"Invalid cursor sort direction: {direction!r}.")

    columns = (order_column,)
    if tie_breaker is not None and _row_key(tie_breaker) != _row_key(order_column):
        columns += (tie_breaker,)

    parsed = Cursor.decode(cursor) if isinstance(cursor, str) else cursor
    if parsed is not None and len(parsed.values) != len(columns):
        raise InvalidCursorError("The cursor doesn't fit this list's sort column and tie-breaker.")

    aliases = select_aliases(query)
    is_prev = parsed is not None and not parsed.points_to_next
    sort_dir = ("desc" if norm_dir == "asc" else "asc") if is_prev else norm_dir
    q, keys = _select_keys(replace(query, orders=()), columns, aliases)
    for column in columns:
        q = q.order_by(column, sort_dir)
    if parsed is not None:
        unique = tie_breaker is not None
        q = q.where_expr(
            _rows_after(columns, parsed.values, sort_dir, aliases=aliases, last_is_unique=unique)
        )
    try:
        rows = await q.limit(per_page + 1).get()
    except (DBError, OverflowError) as exc:
        if parsed is not None and _is_type_mismatch(exc):
            raise InvalidCursorError("The cursor doesn't fit this list's sort column.") from exc
        raise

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

    def _cursor(row: dict[str, Any], *, forward: bool) -> str:
        return Cursor(values=tuple(row[key] for key in keys), points_to_next=forward).encode()

    prev_cursor = _cursor(page_rows[0], forward=False) if has_prev else None
    next_cursor = _cursor(page_rows[-1], forward=True) if has_next else None
    if q.columns != query.columns:
        page_rows = [
            {k: v for k, v in row.items() if not k.startswith("_cursor_")} for row in page_rows
        ]
    items = [mapper(row) for row in page_rows] if mapper is not None else page_rows
    return CursorPaginator(
        items=items,
        per_page=per_page,
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=has_next,
    )
