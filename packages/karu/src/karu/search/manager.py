"""Per-App SearchManager, fluent SearchQueryBuilder, and UnitScope sync suppression."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self

from pydantic import MISSING

from karu._internal.scope import current_unit, require_app, require_unit
from karu.search.engines import NullSearchEngine
from karu.search.types import (
    Searchable,
    SearchEngine,
    SearchQuery,
    SearchResult,
    extract_document,
    resolve_index_name,
)

__all__ = [
    "SearchManager",
    "SearchQueryBuilder",
    "flush",
    "index",
    "is_syncing_disabled",
    "query",
    "remove",
    "search",
    "without_syncing_to_search",
]

_SEARCH_SYNC_DISABLED_KEY = "karu_search_sync_disabled"


def is_syncing_disabled() -> bool:
    """Return True if automatic search indexing is suppressed in the active UnitScope."""
    unit = current_unit()
    if unit is None:
        return False
    return bool(unit.get_extra(_SEARCH_SYNC_DISABLED_KEY, False))


class _WithoutSyncingContext:
    """Sync/async context manager suppressing search indexing inside the active UnitScope."""

    __slots__ = ("_previous", "_unit")

    def __init__(self) -> None:
        self._unit: Any = None
        self._previous: bool = False

    def __enter__(self) -> Self:
        unit = require_unit("karu.search.without_syncing_to_search")
        self._unit = unit
        self._previous = bool(unit.get_extra(_SEARCH_SYNC_DISABLED_KEY, False))
        unit.set_extra(_SEARCH_SYNC_DISABLED_KEY, True)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._unit is not None:
            self._unit.set_extra(_SEARCH_SYNC_DISABLED_KEY, self._previous)
            self._unit = None

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)


@dataclass(frozen=True, slots=True)
class SearchQueryBuilder:
    """Immutable fluent builder for executing search queries via ``SearchManager``."""

    _manager: SearchManager
    _index: str
    _text: str = ""
    _filters: dict[str, Any] = field(default_factory=dict)
    _limit: int = 20
    _page: int = 1
    _order_by: tuple[tuple[str, Literal["asc", "desc"]], ...] = ()
    _vector: tuple[float, ...] | None = None
    _facets: tuple[str, ...] = ()

    def where(self, field_name: str, value: Any) -> SearchQueryBuilder:
        """Add an exact-equality filter condition."""
        merged = dict(self._filters)
        merged[field_name] = value
        return replace(self, _filters=merged)

    def where_eq_if(self, field_name: str, value: Any) -> SearchQueryBuilder:
        """Filter by ``value``, unless it is None or a form field left out of the request."""
        return self if value is None or value is MISSING else self.where(field_name, value)

    def limit(self, n: int) -> SearchQueryBuilder:
        """Set the maximum number of hits per page."""
        return replace(self, _limit=n)

    def page(self, n: int) -> SearchQueryBuilder:
        """Set the 1-based page number."""
        return replace(self, _page=n)

    def order_by(
        self, field_name: str, direction: Literal["asc", "desc"] = "asc"
    ) -> SearchQueryBuilder:
        """Append a sort field and direction."""
        return replace(self, _order_by=(*self._order_by, (field_name, direction)))

    def vector(self, values: Sequence[float]) -> SearchQueryBuilder:
        """Attach a dense query vector for vector or hybrid similarity search."""
        return replace(self, _vector=tuple(float(v) for v in values))

    def facets(self, *fields: str) -> SearchQueryBuilder:
        """Request facet distributions for one or more fields."""
        return replace(self, _facets=(*self._facets, *fields))

    def to_query(self) -> SearchQuery:
        """Build the immutable ``SearchQuery`` represented by this builder."""
        return SearchQuery(
            index=self._index,
            query=self._text,
            filters=dict(self._filters),
            limit=self._limit,
            page=self._page,
            order_by=self._order_by,
            vector=self._vector,
            facets=self._facets,
        )

    async def get(self) -> SearchResult:
        """Execute the query against the bound ``SearchManager``."""
        return await self._manager.engine.search(self.to_query())


class SearchManager:
    """Per-App search manager coordinating indexing, querying, and searchable models."""

    def __init__(
        self,
        *,
        engine: SearchEngine | None = None,
        models: Sequence[type[Any]] = (),
    ) -> None:
        self._engine: SearchEngine = engine if engine is not None else NullSearchEngine()
        self._models: dict[str, type[Any]] = {}
        for model_cls in models:
            self.register_model(model_cls)

    @property
    def engine(self) -> SearchEngine:
        return self._engine

    def register_model(self, model_cls: type[Any]) -> None:
        """Register a searchable model class so CLI commands can import/flush it."""
        if not isinstance(model_cls, type):
            raise TypeError(f"Expected a model class, got {model_cls!r}.")
        index_name = resolve_index_name(model_cls)
        self._models[index_name] = model_cls

    def registered_models(self) -> tuple[type[Any], ...]:
        """Return all registered searchable model classes in registration order."""
        return tuple(self._models.values())

    def registered_indexes(self) -> dict[str, type[Any]]:
        """Return a mapping of ``index_name -> model_cls`` for registered models."""
        return dict(self._models)

    async def index(
        self,
        items: Searchable | Mapping[str, Any] | Sequence[Searchable | Mapping[str, Any]],
        *,
        index: str | None = None,
    ) -> int:
        """Upsert one or more ``Searchable`` objects or document mappings into the engine."""
        if is_syncing_disabled():
            return 0
        batch: Sequence[Any] = (
            (items,)
            if isinstance(items, (Searchable, Mapping)) or not isinstance(items, Sequence)
            else items
        )
        if not batch:
            return 0
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in batch:
            if index is not None:
                target_index = resolve_index_name(index)
            elif isinstance(item, Searchable):
                target_index = resolve_index_name(item)
            else:
                raise ValueError(
                    "index= is required when indexing plain mappings that are not Searchable."
                )
            _, doc = extract_document(item)
            grouped.setdefault(target_index, []).append(doc)
        total = 0
        for idx_name, docs in grouped.items():
            await self._engine.upsert(idx_name, docs)
            total += len(docs)
        return total

    async def remove(
        self,
        items: Searchable | str | Sequence[Searchable | str],
        *,
        index: str | None = None,
    ) -> int:
        """Remove one or more ``Searchable`` objects or document IDs from the engine."""
        if is_syncing_disabled():
            return 0
        batch: Sequence[Any] = (
            (items,)
            if isinstance(items, (str, Searchable)) or not isinstance(items, Sequence)
            else items
        )
        if not batch:
            return 0
        grouped: dict[str, list[str]] = {}
        for item in batch:
            if isinstance(item, Searchable):
                target_index = (
                    resolve_index_name(index) if index is not None else resolve_index_name(item)
                )
                key = str(item.search_key()).strip()
            else:
                if index is None:
                    raise ValueError("index= is required when removing raw document IDs.")
                target_index = resolve_index_name(index)
                key = str(item).strip()
            if key:
                grouped.setdefault(target_index, []).append(key)
        total = 0
        for idx_name, ids in grouped.items():
            await self._engine.delete(idx_name, ids)
            total += len(ids)
        return total

    async def flush(self, index_or_model: str | type[Any] | Searchable) -> None:
        """Remove all documents from ``index_or_model``."""
        await self._engine.flush(resolve_index_name(index_or_model))

    async def search(
        self,
        index_or_model: str | type[Any] | Searchable,
        query: str = "",
        *,
        filters: Mapping[str, Any] | None = None,
        limit: int = 20,
        page: int = 1,
        order_by: Sequence[tuple[str, Literal["asc", "desc"]]] = (),
        vector: Sequence[float] | None = None,
        facets: Sequence[str] = (),
    ) -> SearchResult:
        """Execute a search query against ``index_or_model``."""
        sq = SearchQuery(
            index=resolve_index_name(index_or_model),
            query=query,
            filters=dict(filters) if filters else {},
            limit=limit,
            page=page,
            order_by=tuple(order_by),
            vector=tuple(float(v) for v in vector) if vector is not None else None,
            facets=tuple(facets),
        )
        return await self._engine.search(sq)

    def query(
        self,
        index_or_model: str | type[Any] | Searchable,
        text: str = "",
    ) -> SearchQueryBuilder:
        """Start a fluent ``SearchQueryBuilder`` for ``index_or_model``."""
        return SearchQueryBuilder(
            _manager=self,
            _index=resolve_index_name(index_or_model),
            _text=text,
        )

    def without_syncing_to_search(self) -> _WithoutSyncingContext:
        """Return a sync/async context manager suppressing search indexing in the current scope."""
        return _WithoutSyncingContext()

    async def status(self) -> dict[str, Any]:
        """Return health and diagnostic metadata from the active search engine."""
        return await self._engine.status()


async def search(
    index_or_model: str | type[Any] | Searchable,
    query: str = "",
    *,
    filters: Mapping[str, Any] | None = None,
    limit: int = 20,
    page: int = 1,
    order_by: Sequence[tuple[str, Literal["asc", "desc"]]] = (),
    vector: Sequence[float] | None = None,
    facets: Sequence[str] = (),
) -> SearchResult:
    """Execute a search query using the active App's ``SearchManager``."""
    return await require_app("karu.search.search").search.search(
        index_or_model,
        query,
        filters=filters,
        limit=limit,
        page=page,
        order_by=order_by,
        vector=vector,
        facets=facets,
    )


async def index(
    items: Searchable | Mapping[str, Any] | Sequence[Searchable | Mapping[str, Any]],
    *,
    index: str | None = None,
) -> int:
    """Index one or more items using the active App's ``SearchManager``."""
    return await require_app("karu.search.index").search.index(items, index=index)


async def remove(
    items: Searchable | str | Sequence[Searchable | str],
    *,
    index: str | None = None,
) -> int:
    """Remove one or more items using the active App's ``SearchManager``."""
    return await require_app("karu.search.remove").search.remove(items, index=index)


async def flush(index_or_model: str | type[Any] | Searchable) -> None:
    """Flush an index using the active App's ``SearchManager``."""
    await require_app("karu.search.flush").search.flush(index_or_model)


def query(
    index_or_model: str | type[Any] | Searchable,
    term: str = "",
) -> SearchQueryBuilder:
    """Start a fluent ``SearchQueryBuilder`` on the active App's ``SearchManager``."""
    return require_app("karu.search.query").search.query(index_or_model, term)


def without_syncing_to_search() -> _WithoutSyncingContext:
    """Suppress automatic search indexing inside the active ``UnitScope``."""
    return _WithoutSyncingContext()
