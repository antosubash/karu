"""Immutable ModelQuery wrapper over karu.db.Query with soft deletes and pagination."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import MISSING

from karu._internal.errors import model_not_found
from karu.db import DB, MultipleRowsError, Query, RawExpr
from karu.db._where_in import in_values
from karu.model._helpers import apply_soft_delete, resolve_db
from karu.model._query_relations import QueryRelationsMixin, record_exists, unique_exists
from karu.model._query_writes import QueryWritesMixin
from karu.model._rel_agg import run_aggregates
from karu.model.hydrate import hydrate_row
from karu.model.meta import ModelSpec, model_spec
from karu.model.relations_eager import run_eager_loads
from karu.pagination import (
    Cursor,
    CursorPaginator,
    Paginator,
    SimplePaginator,
    cursor_paginate_query,
    paginate_query,
    simple_paginate_query,
)

__all__ = ["ModelQuery", "query", "record_exists", "unique_exists"]

_SENTINEL: Any = object()


def _call_where(fn: Callable[..., Query], col: str | RawExpr, op_or_val: Any, val: Any) -> Query:
    if op_or_val is _SENTINEL:
        return fn(col)
    if val is _SENTINEL:
        return fn(col, op_or_val)
    return fn(col, op_or_val, val)


@dataclass(frozen=True, slots=True)
class ModelQuery[M](QueryRelationsMixin, QueryWritesMixin):
    """Immutable model-scoped query builder hydrating results into M instances."""

    model_cls: type[M]
    spec: ModelSpec
    db: DB
    base: Query
    _trashed: str = "without"
    _eager: tuple[Any, ...] = ()
    _aggregates: tuple[Any, ...] = ()
    _force_writer: bool = False
    _eager_loader: Callable[[list[M], ModelQuery[M]], Awaitable[list[M]]] | None = None
    _encrypter: Any = None

    def _with_base(self, new_base: Query) -> ModelQuery[M]:
        return replace(self, base=new_base)

    def _effective_query(self) -> Query:
        q = apply_soft_delete(self.base, self.spec, mode=self._trashed)
        return q.use_writer() if self._force_writer else q

    def _hydrate(self, row: dict[str, Any]) -> M:
        return hydrate_row(self.model_cls, row, db=self.db, encrypter=self._encrypter)

    async def _post_hydrate(self, items: list[M]) -> list[M]:
        if items and self._eager_loader is not None:
            items = await self._eager_loader(items, self)
        if items and self._eager:
            items = await run_eager_loads(
                items,
                self._eager,
                db=self.db,
                force_writer=self._force_writer,
                encrypter=self._encrypter,
            )
        if items and self._aggregates:
            items = await run_aggregates(
                items, self._aggregates, db=self.db, force_writer=self._force_writer
            )
        return items

    def with_trashed(self) -> ModelQuery[M]:
        return replace(self, _trashed="with")

    def only_trashed(self) -> ModelQuery[M]:
        return replace(self, _trashed="only")

    def where(
        self, col: str | RawExpr, op_or_val: Any = _SENTINEL, val: Any = _SENTINEL
    ) -> ModelQuery[M]:
        return self._with_base(_call_where(self.base.where, col, op_or_val, val))

    def or_where(
        self, col: str | RawExpr, op_or_val: Any = _SENTINEL, val: Any = _SENTINEL
    ) -> ModelQuery[M]:
        return self._with_base(_call_where(self.base.or_where, col, op_or_val, val))

    def where_eq_if(self, col: str, val: Any) -> ModelQuery[M]:
        return self._with_base(self.base.where_eq_if(col, val))

    def where_contains(self, col: str, needle: str) -> ModelQuery[M]:
        return self._with_base(self.base.where_contains(col, needle))

    def where_contains_if(self, col: str, needle: str | MISSING | None) -> ModelQuery[M]:
        return self._with_base(self.base.where_contains_if(col, needle))

    def where_in(self, col: str, vals: Sequence[Any] | Query | ModelQuery[Any]) -> ModelQuery[M]:
        return self._with_base(self.base.where_in(col, in_values(vals)))

    def where_not_in(
        self, col: str, vals: Sequence[Any] | Query | ModelQuery[Any]
    ) -> ModelQuery[M]:
        return self._with_base(self.base.where_not_in(col, in_values(vals)))

    def where_null(self, col: str) -> ModelQuery[M]:
        return self._with_base(self.base.where_null(col))

    def where_not_null(self, col: str) -> ModelQuery[M]:
        return self._with_base(self.base.where_not_null(col))

    def where_between(self, col: str, low: Any, high: Any) -> ModelQuery[M]:
        return self._with_base(self.base.where_between(col, low, high))

    def where_date(self, col: str, value: Any) -> ModelQuery[M]:
        return self._with_base(self.base.where_date(col, value))

    def where_json(self, col: str, path: str, value: Any) -> ModelQuery[M]:
        return self._with_base(self.base.where_json(col, path, value))

    def where_raw(self, clause: str, params: dict[str, Any] | None = None) -> ModelQuery[M]:
        return self._with_base(self.base.where_raw(clause, params))

    def when(self, cond: Any, fn: Callable[[ModelQuery[M]], ModelQuery[M]]) -> ModelQuery[M]:
        """Apply ``fn`` when ``cond`` is truthy and not a form field left out of the request."""
        return fn(self) if cond and cond is not MISSING else self

    def scope(self, fn: Callable[..., ModelQuery[M]], *args: Any, **kwargs: Any) -> ModelQuery[M]:
        return fn(self, *args, **kwargs)

    def order_by(self, col: str | RawExpr, direction: str = "asc") -> ModelQuery[M]:
        return self._with_base(self.base.order_by(col, direction))

    def latest(self, col: str = "created_at") -> ModelQuery[M]:
        return self._with_base(self.base.latest(col))

    def oldest(self, col: str = "created_at") -> ModelQuery[M]:
        return self._with_base(self.base.oldest(col))

    def limit(self, n: int) -> ModelQuery[M]:
        return self._with_base(self.base.limit(n))

    def without_limit(self) -> ModelQuery[M]:
        return self._with_base(self.base.without_limit())

    def offset(self, n: int) -> ModelQuery[M]:
        return self._with_base(self.base.offset(n))

    def lock_for_update(self) -> ModelQuery[M]:
        return replace(self, base=self.base.lock_for_update(), _force_writer=True)

    def use_writer(self) -> ModelQuery[M]:
        return replace(self, base=self.base.use_writer(), _force_writer=True)

    async def get(self) -> list[M]:
        rows = await self._effective_query().get()
        return await self._post_hydrate([self._hydrate(row) for row in rows])

    async def first(self) -> M | None:
        items = await self.limit(1).get()
        return items[0] if items else None

    async def first_or_fail(self) -> M:
        item = await self.first()
        if item is None:
            raise model_not_found(self.model_cls)
        return item

    async def sole(self) -> M:
        items = await self.limit(2).get()
        if not items:
            raise model_not_found(self.model_cls)
        if len(items) > 1:
            raise MultipleRowsError(f"Expected 1 {self.model_cls.__name__} row, found multiple.")
        return items[0]

    async def find(self, pk: Any) -> M | None:
        return await self.where(self.spec.pk_column, pk).first()

    async def find_or_fail(self, pk: Any) -> M:
        item = await self.find(pk)
        if item is None:
            raise model_not_found(self.model_cls)
        return item

    async def count(self, col: str = "*") -> int:
        return await self._effective_query().count(col)

    async def exists(self) -> bool:
        return await self._effective_query().exists()

    async def pluck(self, col: str) -> list[Any]:
        return await self._effective_query().pluck(col)

    async def value(self, col: str) -> Any:
        return await self._effective_query().value(col)

    async def sum(self, col: str) -> Any:
        return await self._effective_query().sum(col)

    async def avg(self, col: str) -> Any:
        return await self._effective_query().avg(col)

    async def min(self, col: str) -> Any:
        return await self._effective_query().min(col)

    async def max(self, col: str) -> Any:
        return await self._effective_query().max(col)

    async def paginate(self, page: int = 1, per_page: int = 15) -> Paginator[M]:
        page_res = await paginate_query(
            self._effective_query(), page=page, per_page=per_page, mapper=self._hydrate
        )
        page_res.items = await self._post_hydrate(page_res.items)
        return page_res

    async def simple_paginate(self, page: int = 1, per_page: int = 15) -> SimplePaginator[M]:
        page_res = await simple_paginate_query(
            self._effective_query(), page=page, per_page=per_page, mapper=self._hydrate
        )
        page_res.items = await self._post_hydrate(page_res.items)
        return page_res

    async def cursor_paginate(
        self,
        *,
        order_column: str | None = None,
        direction: str = "asc",
        cursor: str | Cursor | None = None,
        per_page: int = 15,
        tie_breaker: Any = _SENTINEL,
    ) -> CursorPaginator[M]:
        eff_tie = self.spec.pk_column if tie_breaker is _SENTINEL else tie_breaker
        page_res = await cursor_paginate_query(
            self._effective_query(),
            order_column=order_column or self.spec.pk_column,
            direction=direction,
            cursor=cursor,
            per_page=per_page,
            tie_breaker=eff_tie,
            mapper=self._hydrate,
        )
        page_res.items = await self._post_hydrate(page_res.items)
        return page_res

    async def chunk(self, size: int, fn: Callable[[list[M]], Awaitable[Any] | Any]) -> None:
        if size <= 0:
            raise ValueError("chunk size must be positive.")
        offset = self.base._offset or 0
        while True:
            batch = await self.limit(size).offset(offset).get()
            if not batch:
                break
            res = fn(batch)
            if inspect.isawaitable(res):
                await res
            if len(batch) < size:
                break
            offset += size

    @contextlib.asynccontextmanager
    async def cursor(self) -> AsyncGenerator[AsyncIterator[M]]:
        async with self._effective_query().cursor() as rows:

            async def _iter() -> AsyncIterator[M]:
                async for row in rows:
                    yield self._hydrate(row)

            yield _iter()


def query[M](cls: type[M], *, db: DB | None = None, encrypter: Any = None) -> ModelQuery[M]:
    """Create an immutable ModelQuery scoped to cls and db (or active UnitScope DB)."""
    spec = model_spec(cls)
    resolved_db = resolve_db(db, "model.query()")
    return ModelQuery(
        model_cls=cls,
        spec=spec,
        db=resolved_db,
        base=resolved_db.table(spec.table),
        _encrypter=encrypter,
    )
