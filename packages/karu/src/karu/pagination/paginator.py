"""Offset and simple (no-COUNT) pagination containers and query helpers."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu._internal.errors import BadRequestError
from karu.pagination.cursor import ScrollMetadata, check_per_page

__all__ = [
    "InvalidPageError",
    "Paginator",
    "SimplePaginator",
    "paginate_query",
    "simple_paginate_query",
]


MAX_OFFSET = 2**63 - 1  # the largest OFFSET that SQLite and PostgreSQL accept


async def _fetch_page(query: Any, page: int, per_page: int, limit: int) -> list[dict[str, Any]]:
    """Return up to ``limit`` rows from the start of a page."""
    return list(await query.limit(limit).offset((page - 1) * per_page).get())


class InvalidPageError(BadRequestError, ValueError):
    """The page number can't name a page, as ``?page=0`` can't (400)."""


def check_page_args(page: int, per_page: int) -> None:
    if isinstance(page, bool):
        raise ValueError(f"page must be an integer >= 1, got {page!r}.")
    check_per_page(per_page)
    if page < 1 or (page - 1) * per_page > MAX_OFFSET:
        raise InvalidPageError(
            "page must be an integer >= 1 that the database can reach, got {page}.",
            values={"page": page},
        )


class _OffsetPage:
    """Page numbers and row positions shared by the offset paginators."""

    __slots__ = ()

    if TYPE_CHECKING:
        items: list[Any]
        per_page: int
        current_page: int

        @property
        def has_more_pages(self) -> bool: ...

        def to_dict(self) -> dict[str, Any]: ...

    @property
    def from_(self) -> int | None:
        if not self.items:
            return None
        return (self.current_page - 1) * self.per_page + 1

    @property
    def to(self) -> int | None:
        start = self.from_
        if start is None:
            return None
        return start + len(self.items) - 1

    @property
    def has_previous_page(self) -> bool:
        return self.current_page > 1

    @property
    def next_page(self) -> int | None:
        return self.current_page + 1 if self.has_more_pages else None

    @property
    def previous_page(self) -> int | None:
        return self.current_page - 1 if self.has_previous_page else None

    def scroll_metadata(self, page_name: str = "page") -> ScrollMetadata:
        """Describe this page for ``inertia.scroll()``."""
        return ScrollMetadata(page_name, self.previous_page, self.next_page, self.current_page)

    def __karu_json__(self) -> dict[str, Any]:
        return self.to_dict()


@dataclass(slots=True)
class Paginator[T](_OffsetPage):
    """Length-aware offset paginator backed by a total row count."""

    items: list[T]
    total: int
    per_page: int
    current_page: int

    @property
    def last_page(self) -> int:
        return max(1, math.ceil(self.total / self.per_page))

    @property
    def has_more_pages(self) -> bool:
        return self.current_page < self.last_page

    def map[U](self, fn: Callable[[T], U]) -> Paginator[U]:
        return Paginator(
            items=[fn(item) for item in self.items],
            total=self.total,
            per_page=self.per_page,
            current_page=self.current_page,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.items),
            "total": self.total,
            "per_page": self.per_page,
            "current_page": self.current_page,
            "last_page": self.last_page,
            "from": self.from_,
            "to": self.to,
            "next_page": self.next_page,
            "previous_page": self.previous_page,
            "has_more_pages": self.has_more_pages,
        }


@dataclass(slots=True)
class SimplePaginator[T](_OffsetPage):
    """Offset paginator that fetches per_page + 1 rows and skips the COUNT query."""

    items: list[T]
    per_page: int
    current_page: int
    has_more: bool

    @property
    def has_more_pages(self) -> bool:
        return self.has_more

    def map[U](self, fn: Callable[[T], U]) -> SimplePaginator[U]:
        return SimplePaginator(
            items=[fn(item) for item in self.items],
            per_page=self.per_page,
            current_page=self.current_page,
            has_more=self.has_more,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.items),
            "per_page": self.per_page,
            "current_page": self.current_page,
            "from": self.from_,
            "to": self.to,
            "next_page": self.next_page,
            "previous_page": self.previous_page,
            "has_more_pages": self.has_more_pages,
        }


async def paginate_query[T](
    query: Any,
    *,
    page: int = 1,
    per_page: int = 15,
    mapper: Callable[[dict[str, Any]], T] | None = None,
) -> Paginator[Any]:
    """Run COUNT(*) and a paged SELECT against query and return a Paginator."""
    check_page_args(page, per_page)
    total = int(await query.count())
    rows = await _fetch_page(query, page, per_page, per_page)
    items = [mapper(row) for row in rows] if mapper is not None else rows
    return Paginator(items=items, total=total, per_page=per_page, current_page=page)


async def simple_paginate_query[T](
    query: Any,
    *,
    page: int = 1,
    per_page: int = 15,
    mapper: Callable[[dict[str, Any]], T] | None = None,
) -> SimplePaginator[Any]:
    """Fetch per_page + 1 rows without issuing a COUNT query."""
    check_page_args(page, per_page)
    rows = await _fetch_page(query, page, per_page, per_page + 1)
    has_more = len(rows) > per_page
    page_rows = rows[:per_page]
    items = [mapper(row) for row in page_rows] if mapper is not None else page_rows
    return SimplePaginator(
        items=items,
        per_page=per_page,
        current_page=page,
        has_more=has_more,
    )
