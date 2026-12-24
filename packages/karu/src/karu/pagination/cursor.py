"""Keyset cursor encoding, scroll metadata, and bidirectional cursor pagination."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from karu._internal.json import decode_json, encode_json

__all__ = [
    "Cursor",
    "CursorPaginator",
    "ScrollMetadata",
    "cursor_paginate_query",
]


def _encode_cursor_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return {"__t": "dt", "v": value.isoformat()}
    if isinstance(value, date):
        return {"__t": "d", "v": value.isoformat()}
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Cannot encode non-finite Decimal cursor value: {value!r}.")
        return {"__t": "dec", "v": format(value, "f")}
    if isinstance(value, UUID):
        return {"__t": "uuid", "v": str(value)}
    return value


def _decode_cursor_value(raw: Any) -> Any:
    if isinstance(raw, dict):
        if set(raw.keys()) != {"__t", "v"} or not isinstance(raw["v"], str):
            raise ValueError("Malformed cursor value.")
        tag, text = raw["__t"], raw["v"]
        try:
            if tag == "dt":
                return datetime.fromisoformat(text)
            if tag == "d":
                return date.fromisoformat(text)
            if tag == "dec":
                val = Decimal(text)
                if not val.is_finite():
                    raise ValueError("Malformed cursor value.")
                return val
            if tag == "uuid":
                return UUID(text)
        except (ValueError, InvalidOperation) as exc:
            raise ValueError("Malformed cursor value.") from exc
        raise ValueError("Malformed cursor value.")
    return raw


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
            raise ValueError("Cursor must be a non-empty string.")
        if len(raw) % 4 == 1:
            raise ValueError("Invalid cursor encoding.")
        padded = raw + "=" * (-len(raw) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
            if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != raw.rstrip("="):
                raise ValueError("Invalid cursor encoding.")
            payload = decode_json(decoded)
        except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
            raise ValueError("Invalid cursor encoding.") from exc
        if not isinstance(payload, dict) or set(payload.keys()) != {"v", "n"}:
            raise ValueError("Malformed cursor payload.")
        vals = payload["v"]
        points_to_next = payload["n"]
        if not isinstance(vals, list) or not vals or not isinstance(points_to_next, bool):
            raise ValueError("Malformed cursor payload.")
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


def _clear_orders(query: Any) -> Any:
    """Clear existing ORDER BY clauses for deterministic cursor pagination order."""
    orders = getattr(query, "orders", None)
    if not isinstance(orders, tuple) or not is_dataclass(query) or not orders:
        return query
    return replace(query, orders=())


def _quote_ident(name: str) -> str:
    from karu.db.dialect import validate_identifier

    validate_identifier(name)
    return ".".join(f'"{part}"' for part in name.split("."))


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
    from karu.db.query_clauses import coerce_dialect_value

    validate_identifier(order_column)
    col_key = order_column.split(".")[-1]
    tie_key = tie_breaker.split(".")[-1] if tie_breaker is not None else None
    use_tie = tie_breaker is not None and tie_key != col_key
    if use_tie and tie_breaker is not None:
        validate_identifier(tie_breaker)

    parsed: Cursor | None
    if cursor is None:
        parsed = None
    elif isinstance(cursor, str):
        parsed = Cursor.decode(cursor)
    else:
        parsed = cursor

    if parsed is not None and use_tie and len(parsed.values) < 2:
        raise ValueError("Cursor is missing tie-breaker value.")

    is_prev = parsed is not None and not parsed.points_to_next
    sort_dir = ("desc" if norm_dir == "asc" else "asc") if is_prev else norm_dir
    q = _clear_orders(query)
    if parsed is not None:
        op = ">" if sort_dir == "asc" else "<"
        if use_tie and tie_breaker is not None:
            o_sql = _quote_ident(order_column)
            t_sql = _quote_ident(tie_breaker)
            dialect_name = getattr(getattr(getattr(query, "db", None), "dialect", None), "name", "")
            v0 = coerce_dialect_value(parsed.values[0], dialect_name)
            v1 = coerce_dialect_value(parsed.values[1], dialect_name)
            q = q.where_raw(
                f"({o_sql} {op} :_karu_cur_0 OR "
                f"({o_sql} = :_karu_cur_0 AND {t_sql} {op} :_karu_cur_1))",
                {"_karu_cur_0": v0, "_karu_cur_1": v1},
            )
        else:
            q = q.where(order_column, op, parsed.values[0])
    q = q.order_by(order_column, sort_dir)
    if use_tie and tie_breaker is not None:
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
        if use_tie and tie_key is not None:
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
