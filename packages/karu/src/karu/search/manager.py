"""Per-App SearchManager, fluent SearchQueryBuilder, and sync suppression."""

from __future__ import annotations

import contextvars
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, Self

from pydantic import MISSING

from karu._internal.json import encode_json
from karu._internal.scope import UnitScope, current_unit, require_app, require_unit
from karu.search._models import declared_names, search_relations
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

# The units of work with an open block. Jobs and background work started inside a block run in a
# unit of their own, and sync as usual.
_syncing_disabled_in: contextvars.ContextVar[tuple[UnitScope, ...]] = contextvars.ContextVar(
    "karu_search_syncing_disabled_in", default=()
)


def is_syncing_disabled() -> bool:
    """Return True if search indexing is suppressed in the current task and unit of work."""
    return current_unit() in _syncing_disabled_in.get()


class _WithoutSyncingContext:
    """Sync/async context manager suppressing search indexing in the current task."""

    __slots__ = ("_token",)

    def __enter__(self) -> Self:
        unit = require_unit("karu.search.without_syncing_to_search")
        self._token = _syncing_disabled_in.set((*_syncing_disabled_in.get(), unit))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        _syncing_disabled_in.reset(self._token)

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)


@dataclass(frozen=True, slots=True)
class SearchQueryBuilder:
    """Immutable fluent builder for executing search queries via ``SearchManager``."""

    _manager: SearchManager
    _query: SearchQuery

    def _with(self, **changes: Any) -> SearchQueryBuilder:
        return replace(self, _query=replace(self._query, **changes))

    def where(self, field_name: str, value: Any) -> SearchQueryBuilder:
        """Add an exact-equality filter condition.

        A field has one condition: a second one with another value raises ``ValueError``.
        """
        filters = self._query.filters
        changed = self._with(filters={**filters, field_name: value})
        # As JSON, where True isn't 1.
        if field_name in filters and encode_json(filters[field_name]) != encode_json(
            changed._query.filters[field_name]
        ):
            raise ValueError(
                f"The search is already filtered by another value of {field_name!r}. "
                "A field can have only one where()."
            )
        return changed

    def where_eq_if(self, field_name: str, value: Any) -> SearchQueryBuilder:
        """Filter by ``value``, unless it is None or a form field left out of the request."""
        return self if value is None or value is MISSING else self.where(field_name, value)

    def limit(self, n: int) -> SearchQueryBuilder:
        """Set the maximum number of hits per page."""
        return self._with(limit=n)

    def page(self, n: int) -> SearchQueryBuilder:
        """Set the 1-based page number."""
        return self._with(page=n)

    def order_by(
        self, field_name: str, direction: Literal["asc", "desc"] = "asc"
    ) -> SearchQueryBuilder:
        """Append a sort field and direction."""
        return self._with(order_by=(*self._query.order_by, (field_name, direction)))

    def vector(self, values: Sequence[float]) -> SearchQueryBuilder:
        """Rank hits by similarity to a dense query vector; any search text must match too."""
        return self._with(vector=tuple(values))

    def hybrid(self, *, rrf_k: int = 60) -> SearchQueryBuilder:
        """Fuse full-text and vector rankings via Reciprocal Rank Fusion (RRF)."""
        return self._with(mode="hybrid", rrf_k=rrf_k)

    def facets(self, *fields: str) -> SearchQueryBuilder:
        """Request facet distributions for one or more fields."""
        return self._with(facets=(*self._query.facets, *fields))

    def to_query(self) -> SearchQuery:
        """Build the immutable ``SearchQuery`` represented by this builder."""
        return self._query

    async def get(self) -> SearchResult:
        """Execute the query against the bound ``SearchManager``."""
        return await self._manager.engine.search(self._query)


def _with_index(
    items: Any, index: str | None, *, single: tuple[type[Any], ...]
) -> Iterator[tuple[Any, str]]:
    """Pair one item or each of several with the index it belongs to."""
    explicit = resolve_index_name(index) if index is not None else None
    is_batch = isinstance(items, Sequence) and not isinstance(items, single)
    for item in items if is_batch else (items,):
        if explicit is None and not isinstance(item, Searchable):
            raise ValueError("index= is required for items that are not Searchable.")
        yield item, explicit or resolve_index_name(item)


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
        """Register a searchable model class so CLI commands can import/flush it.

        An index holds one model: a second class with the same index name raises ``ValueError``.
        """
        if not isinstance(model_cls, type):
            raise TypeError(f"Expected a model class, got {model_cls!r}.")
        index_name = resolve_index_name(model_cls)
        declared_names(model_cls, "__search_filter_only__")
        search_relations(model_cls)
        registered = self._models.setdefault(index_name, model_cls)
        if registered is not model_cls:
            raise ValueError(
                f"{registered.__qualname__} and {model_cls.__qualname__} both use the search index "
                f"{index_name!r}; give each model its own searchable_as() name."
            )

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
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item, target in _with_index(items, index, single=(Searchable, Mapping)):
            grouped.setdefault(target, []).append(extract_document(item))
        for target, docs in grouped.items():
            await self._engine.upsert(target, docs)
        return sum(map(len, grouped.values()))

    async def remove(
        self,
        items: Searchable | str | Sequence[Searchable | str],
        *,
        index: str | None = None,
    ) -> int:
        """Remove one or more ``Searchable`` objects or document IDs from the engine."""
        if is_syncing_disabled():
            return 0
        grouped: dict[str, list[str]] = {}
        for item, target in _with_index(items, index, single=(Searchable, str)):
            key = str(item.search_key() if isinstance(item, Searchable) else item).strip()
            if key:
                grouped.setdefault(target, []).append(key)
        for target, ids in grouped.items():
            await self._engine.delete(target, ids)
        return sum(map(len, grouped.values()))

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
            vector=tuple(vector) if vector is not None else None,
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
            _query=SearchQuery(resolve_index_name(index_or_model), text),
        )

    def without_syncing_to_search(self) -> _WithoutSyncingContext:
        """Return a sync/async context manager suppressing search indexing in the current task."""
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
    """Suppress search indexing in the current task and unit of work."""
    return _WithoutSyncingContext()
