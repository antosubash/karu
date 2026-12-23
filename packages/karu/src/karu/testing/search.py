"""Instance-scoped SearchFake helper for asserting search operations in tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Self

from karu.search.engines import MemorySearchEngine
from karu.search.manager import SearchManager
from karu.search.types import (
    Searchable,
    SearchQuery,
    SearchResult,
    extract_document,
    resolve_index_name,
)

__all__ = ["SearchFake", "fake_search"]


class _RecordingSearchEngine:
    """In-memory search engine recording all upsert, delete, flush, and search calls."""

    def __init__(self) -> None:
        self._inner = MemorySearchEngine()
        self.indexed: list[tuple[str, dict[str, Any]]] = []
        self.deleted: list[tuple[str, str]] = []
        self.flushed: list[str] = []
        self.searched: list[SearchQuery] = []

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        for raw in documents:
            _, doc = extract_document(raw)
            self.indexed.append((index, dict(doc)))
        await self._inner.upsert(index, documents)

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        for doc_id in ids:
            self.deleted.append((index, str(doc_id)))
        await self._inner.delete(index, ids)

    async def flush(self, index: str) -> None:
        self.flushed.append(index)
        await self._inner.flush(index)

    async def search(self, query: SearchQuery) -> SearchResult:
        self.searched.append(query)
        return await self._inner.search(query)

    async def status(self) -> dict[str, Any]:
        inner_status = await self._inner.status()
        return {**inner_status, "engine": "fake"}


class SearchFake:
    """Swap an App's SearchManager with a recording MemorySearchEngine (sync or async)."""

    def __init__(self, app_or_client: Any) -> None:
        self._app = getattr(app_or_client, "app", app_or_client)
        self._engine = _RecordingSearchEngine()
        self._manager = SearchManager(
            engine=self._engine,
            models=self._app.search.registered_models(),
        )
        self._previous: SearchManager | None = None
        self._active = False

    def __enter__(self) -> Self:
        self._previous = self._app.swap_search(self._manager)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            if self._previous is not None:
                self._app.swap_search(self._previous)
            self._previous = None
            self._active = False

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)

    @property
    def indexed(self) -> list[tuple[str, dict[str, Any]]]:
        return list(self._engine.indexed)

    @property
    def deleted(self) -> list[tuple[str, str]]:
        return list(self._engine.deleted)

    @property
    def flushed(self) -> list[str]:
        return list(self._engine.flushed)

    @property
    def searched(self) -> list[SearchQuery]:
        return list(self._engine.searched)

    def assert_indexed(
        self,
        index_or_model: str | type[Any] | Searchable | None = None,
        *,
        doc_id: str | None = None,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        """Assert at least one document was indexed (optionally matching index/id/predicate)."""
        target_index = resolve_index_name(index_or_model) if index_or_model is not None else None
        matches = [
            doc
            for idx, doc in self._engine.indexed
            if (target_index is None or idx == target_index)
            and (doc_id is None or str(doc.get("id")) == str(doc_id))
            and (predicate is None or predicate(doc))
        ]
        if not matches:
            raise AssertionError(
                f"Expected matching indexed document (index={target_index!r}, doc_id={doc_id!r})."
            )

    def assert_deleted(
        self,
        index_or_model: str | type[Any] | Searchable | None = None,
        *,
        doc_id: str | None = None,
    ) -> None:
        """Assert at least one document was deleted (optionally matching index/id)."""
        target_index = resolve_index_name(index_or_model) if index_or_model is not None else None
        matches = [
            key
            for idx, key in self._engine.deleted
            if (target_index is None or idx == target_index)
            and (doc_id is None or key == str(doc_id))
        ]
        if not matches:
            raise AssertionError(
                f"Expected matching deleted document (index={target_index!r}, doc_id={doc_id!r})."
            )

    def assert_flushed(
        self,
        index_or_model: str | type[Any] | Searchable | None = None,
    ) -> None:
        """Assert an index was flushed (or any index when omitted)."""
        if index_or_model is None:
            if not self._engine.flushed:
                raise AssertionError("Expected at least one search index to be flushed.")
            return
        target_index = resolve_index_name(index_or_model)
        if target_index not in self._engine.flushed:
            raise AssertionError(
                f"Expected search index {target_index!r} to be flushed, "
                f"got {self._engine.flushed!r}."
            )

    def assert_searched(
        self,
        index_or_model: str | type[Any] | Searchable | None = None,
        *,
        query: str | None = None,
        predicate: Callable[[SearchQuery], bool] | None = None,
    ) -> None:
        """Assert at least one search query was executed matching the given criteria."""
        target_index = resolve_index_name(index_or_model) if index_or_model is not None else None
        matches = [
            sq
            for sq in self._engine.searched
            if (target_index is None or sq.index == target_index)
            and (query is None or sq.query == query)
            and (predicate is None or predicate(sq))
        ]
        if not matches:
            raise AssertionError(
                f"Expected matching search query (index={target_index!r}, query={query!r})."
            )


def fake_search(app_or_client: Any) -> SearchFake:
    """Create a ``SearchFake`` context manager bound to ``app_or_client``."""
    return SearchFake(app_or_client)
