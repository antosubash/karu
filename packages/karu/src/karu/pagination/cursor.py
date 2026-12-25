"""Keyset cursor encoding, scroll metadata, and bidirectional cursor pagination."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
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


def check_per_page(per_page: int) -> None:
    if isinstance(per_page, bool) or per_page < 1:
        raise ValueError(f"per_page must be an integer >= 1, got {per_page!r}.")


def _plain_decimal(text: str) -> Decimal:
    """Read what ``encode`` writes. An exponent could stand for gigabytes of digits."""
    if "e" in text.lower():
        raise ValueError("Unexpected exponent in a cursor.")
    return Decimal(text)


def is_type_mismatch(exc: Any) -> bool:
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
    """Build the condition for the rows that come after ``values`` in the sort order."""

    def _build(column: Callable[[str], Any], dialect: Any) -> Any:
        from karu.db.query_clauses import bind_value, raw_condition

        def _bind(name: str, value: Any) -> Any:
            if dialect.name == "sqlite" and isinstance(value, timedelta):
                raise InvalidCursorError("SQLite has no columns for a time interval.")
            return bind_value(value, raw=name in aliases)

        def _left(name: str) -> Any:  # an alias can't be used in WHERE, only what it stands for
            return raw_condition(aliases[name].expr) if name in aliases else column(name)

        keys = [(_left(n), _bind(n, value)) for n, value in zip(columns, values, strict=True)]
        return keyset_condition(keys, sort_dir, dialect.name, last_is_unique=last_is_unique)

    return _build


def keyset_condition(
    keys: Sequence[tuple[Any, Any]], sort_dir: str, dialect_name: str, *, last_is_unique: bool
) -> Any:
    """Match the rows after the one that has the given values, as ``(column, bound value)`` pairs.

    NULLs need their own branches: SQLite sorts them before every value and PostgreSQL after,
    and no row compares as greater or smaller than NULL. Only the first column may have them, or
    the last one if it isn't unique.
    """
    import sqlalchemy as sa

    nulls_last = (dialect_name == "sqlite") == (sort_dir == "desc")
    (col, bound), rest = keys[0], keys[1:]
    if bound is None:
        later: Any = sa.false() if nulls_last else col.is_not(None)
    else:
        later = col > bound if sort_dir == "asc" else col < bound
        if nulls_last and (rest or not last_is_unique):
            later = sa.or_(later, col.is_(None))
    if not rest:
        return later
    same = col.is_(None) if bound is None else col == bound
    tail = keyset_condition(rest, sort_dir, dialect_name, last_is_unique=True)
    after = sa.or_(later, sa.and_(same, tail))
    if bound is None or nulls_last:
        return after
    # Follows from the rest, but without it the database can't seek in an index.
    start = col >= bound if sort_dir == "asc" else col <= bound
    return sa.and_(start, after)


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

    check_per_page(per_page)
    columns = (order_column,)
    if tie_breaker is not None and _row_key(tie_breaker) != _row_key(order_column):
        columns += (tie_breaker,)

    parsed = read_cursor(cursor, len(columns))
    # The list's own ``id`` is never NULL. A joined table's column may be.
    own_id = _row_key(tie_breaker or "") == "id" and not (query.joins or query.unions)
    if parsed is not None and own_id and parsed.values[-1] is None:
        raise InvalidCursorError("The cursor doesn't name a row.")
    sort_dir = cursor_direction(direction, parsed)
    aliases = select_aliases(query)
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
        if parsed is not None and is_type_mismatch(exc):
            raise InvalidCursorError("The cursor doesn't fit this list's sort column.") from exc
        raise

    page = cursor_page(rows, per_page, parsed, lambda row: tuple(row[key] for key in keys))
    if q.columns != query.columns:
        page.items = [
            {k: v for k, v in row.items() if not k.startswith("_cursor_")} for row in page.items
        ]
    return page if mapper is None else page.map(mapper)


def cursor_page[T](
    rows: Sequence[T],
    per_page: int,
    cursor: Cursor | None,
    sort_values: Callable[[T], tuple[Any, ...]],
) -> CursorPaginator[T]:
    """Build a page from up to ``per_page + 1`` rows, read in the direction of ``cursor``."""
    extra = len(rows) > per_page
    items = list(rows[:per_page])
    backwards = cursor is not None and not cursor.points_to_next
    if backwards:
        items.reverse()
    has_next = bool(items) and (backwards or extra)
    has_prev = bool(items) and (extra if backwards else cursor is not None)

    def _cursor(row: T, *, forward: bool) -> str:
        return Cursor(values=sort_values(row), points_to_next=forward).encode()

    return CursorPaginator(
        items=items,
        per_page=per_page,
        next_cursor=_cursor(items[-1], forward=True) if has_next else None,
        prev_cursor=_cursor(items[0], forward=False) if has_prev else None,
        has_more=has_next,
    )


def cursor_direction(direction: str, cursor: Cursor | None) -> str:
    """Return the sort direction to read rows in: the opposite one for the page before."""
    wanted = direction.strip().lower()
    if wanted not in {"asc", "desc"}:
        raise ValueError(f"Invalid cursor sort direction: {direction!r}.")
    if cursor is None or cursor.points_to_next:
        return wanted
    return "desc" if wanted == "asc" else "asc"


def read_cursor(cursor: str | Cursor | None, columns: int) -> Cursor | None:
    """Decode a cursor and check that it holds a value for each sort column."""
    parsed = Cursor.decode(cursor) if isinstance(cursor, str) else cursor
    if parsed is not None and len(parsed.values) != columns:
        raise InvalidCursorError("The cursor doesn't fit this list's sort column and tie-breaker.")
    return parsed
