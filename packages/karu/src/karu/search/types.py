"""Core types, protocols, and document helpers for karu.search."""

from __future__ import annotations

import inspect
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from karu._internal.errors import KaruError

__all__ = [
    "SearchEngine",
    "SearchError",
    "SearchHit",
    "SearchQuery",
    "SearchResult",
    "Searchable",
    "extract_document",
    "flatten_searchable_text",
    "resolve_index_name",
]


class SearchError(KaruError):
    """Raised when a search engine operation fails or is misconfigured."""

    status_code: int = 502


@runtime_checkable
class Searchable(Protocol):
    """Protocol implemented by models or domain objects indexed into ``karu.search``."""

    def searchable_as(self) -> str: ...

    def search_key(self) -> str: ...

    def to_searchable_array(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A single document returned by a search engine query."""

    id: str
    document: dict[str, Any]
    score: float | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Paginated search result with total hit count and optional facet distributions."""

    hits: tuple[SearchHit, ...]
    total: int
    page: int = 1
    per_page: int = 20
    facets: dict[str, dict[str, int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """Immutable search request passed to ``SearchEngine.search()``."""

    index: str
    query: str = ""
    filters: dict[str, Any] = field(default_factory=dict, kw_only=True)
    limit: int = field(default=20, kw_only=True)
    page: int = field(default=1, kw_only=True)
    order_by: tuple[tuple[str, Literal["asc", "desc"]], ...] = field(default=(), kw_only=True)
    vector: tuple[float, ...] | None = field(default=None, kw_only=True)
    facets: tuple[str, ...] = field(default=(), kw_only=True)

    def __post_init__(self) -> None:
        cleaned_index = self.index.strip() if isinstance(self.index, str) else ""
        if not cleaned_index:
            raise ValueError("SearchQuery.index must be a non-empty string.")
        if self.limit < 1:
            raise ValueError(f"SearchQuery.limit must be >= 1, got {self.limit}.")
        if self.page < 1:
            raise ValueError(f"SearchQuery.page must be >= 1, got {self.page}.")
        normalized_orders: list[tuple[str, Literal["asc", "desc"]]] = []
        for field_name, direction in self.order_by:
            norm_dir = direction.strip().lower()
            if norm_dir not in ("asc", "desc"):
                raise ValueError(f"Invalid sort direction {direction!r}; expected 'asc' or 'desc'.")
            if not field_name or not field_name.strip():
                raise ValueError("Sort field name must be a non-empty string.")
            normalized_orders.append((field_name.strip(), "asc" if norm_dir == "asc" else "desc"))
        normalized_vec: tuple[float, ...] | None = None
        if self.vector is not None:
            coerced = tuple(float(v) for v in self.vector)
            if not coerced:
                raise ValueError("SearchQuery.vector must contain at least one element.")
            for v in coerced:
                if not math.isfinite(v):
                    raise ValueError(f"SearchQuery.vector element must be finite, got {v!r}.")
            normalized_vec = coerced
        object.__setattr__(self, "index", cleaned_index)
        object.__setattr__(self, "order_by", tuple(normalized_orders))
        object.__setattr__(self, "vector", normalized_vec)
        object.__setattr__(self, "facets", tuple(f.strip() for f in self.facets if f.strip()))


@runtime_checkable
class SearchEngine(Protocol):
    """Backend-agnostic protocol implemented by all Karu search engines."""

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None: ...

    async def delete(self, index: str, ids: Sequence[str]) -> None: ...

    async def flush(self, index: str) -> None: ...

    async def search(self, query: SearchQuery) -> SearchResult: ...

    async def status(self) -> dict[str, Any]: ...


def resolve_index_name(index_or_model: str | type[Any] | Searchable) -> str:
    """Resolve an index name from a string, ``Searchable`` instance, or model class."""
    if isinstance(index_or_model, str):
        cleaned = index_or_model.strip()
        if not cleaned:
            raise ValueError("Search index name must be a non-empty string.")
        return cleaned
    if isinstance(index_or_model, type):
        attr = getattr(index_or_model, "searchable_as", None)
        if callable(attr):
            try:
                sig = inspect.signature(attr)
                required = [
                    p
                    for p in sig.parameters.values()
                    if p.default is inspect.Parameter.empty
                    and p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                if not required:
                    name = str(attr()).strip()
                    if name:
                        return name
            except (TypeError, ValueError):
                pass
        for fallback_attr in ("__search_index__", "__table__"):
            val = getattr(index_or_model, fallback_attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return index_or_model.__name__.lower()
    if isinstance(index_or_model, Searchable):
        name = str(index_or_model.searchable_as()).strip()
        if not name:
            raise ValueError(
                f"{type(index_or_model).__qualname__}.searchable_as() returned an empty index name."
            )
        return name
    raise TypeError(
        f"Expected index name str, Searchable instance, or model class; got {index_or_model!r}."
    )


def without_private_fields(model_cls: type[Any], document: Mapping[str, Any]) -> dict[str, Any]:
    """Copy ``document`` without ``model_cls``'s hidden and encrypted fields (or their columns)."""
    spec = getattr(model_cls, "__karu_model_spec__", None)
    if spec is None:
        return dict(document)
    fields = spec.hidden_fields | spec.encrypted_fields
    private = fields | {spec.field_to_column[name] for name in fields}
    return {key: value for key, value in document.items() if key not in private}


def extract_document(item: Searchable | Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Normalize a ``Searchable`` or mapping into ``(doc_id, document_dict)``.

    A model's ``model.hidden()`` and ``model.encrypted()`` fields are dropped from its document.
    """
    if isinstance(item, Searchable):
        doc_id = str(item.search_key()).strip()
        if not doc_id:
            raise ValueError(f"{type(item).__qualname__}.search_key() returned an empty key.")
        raw = item.to_searchable_array()
        if not isinstance(raw, Mapping):
            raise TypeError(
                f"{type(item).__qualname__}.to_searchable_array() must return a mapping."
            )
        doc = without_private_fields(type(item), raw)
        doc.setdefault("id", doc_id)
        return doc_id, doc
    if isinstance(item, Mapping):
        doc = dict(item)
        raw_id = doc.get("id")
        if raw_id is None or not str(raw_id).strip():
            raise ValueError("Search document mapping must include a non-empty 'id' field.")
        doc_id = str(raw_id).strip()
        doc["id"] = doc_id
        return doc_id, doc
    raise TypeError(f"Expected Searchable or mapping, got {type(item).__qualname__}.")


def flatten_searchable_text(
    doc: Mapping[str, Any],
    *,
    exclude_keys: frozenset[str] = frozenset({"embedding", "vector"}),
) -> str:
    """Flatten string/scalar fields of a document into a single full-text string."""
    parts: list[str] = []

    def _collect(val: Any) -> None:
        if val is None or isinstance(val, bool):
            return
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                parts.append(stripped)
            return
        if isinstance(val, (int, float, Decimal)):
            parts.append(str(val))
            return
        if isinstance(val, Mapping):
            for k, v in val.items():
                if str(k) not in exclude_keys:
                    _collect(v)
            return
        if isinstance(val, Sequence) and not isinstance(val, (bytes, bytearray)):
            if val and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
                return
            for elem in val:
                _collect(elem)

    for key, val in doc.items():
        if str(key) not in exclude_keys:
            _collect(val)
    return " ".join(parts)
