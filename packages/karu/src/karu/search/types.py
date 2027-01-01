"""Core types, protocols, and document helpers for karu.search."""

from __future__ import annotations

import inspect
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from karu._internal.errors import KaruError
from karu._internal.json import decode_json, encode_json
from karu.search._models import declared_names, private_names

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
    "to_json_document",
    "without_private_fields",
]


class SearchError(KaruError):
    """Raised when a search engine operation fails or is misconfigured."""


@runtime_checkable
class Searchable(Protocol):
    """Protocol implemented by models or domain objects indexed into ``karu.search``.

    Make ``searchable_as()`` a classmethod: searching, importing and flushing by class need it
    without an instance. ``search_key()`` is the id the document is stored and removed under.
    """

    @classmethod
    def searchable_as(cls) -> str: ...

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
    """Immutable search request passed to ``SearchEngine.search()``.

    ``filters`` are converted to the JSON values that ``to_json_document()`` makes of documents.
    """

    index: str
    query: str = ""
    filters: dict[str, Any] = field(default_factory=dict, kw_only=True)
    limit: int = field(default=20, kw_only=True)
    page: int = field(default=1, kw_only=True)
    order_by: tuple[tuple[str, Literal["asc", "desc"]], ...] = field(default=(), kw_only=True)
    vector: tuple[float, ...] | None = field(default=None, kw_only=True)
    facets: tuple[str, ...] = field(default=(), kw_only=True)
    mode: Literal["default", "hybrid"] = field(default="default", kw_only=True)
    rrf_k: int = field(default=60, kw_only=True)

    def __post_init__(self) -> None:
        cleaned_index = self.index.strip() if isinstance(self.index, str) else ""
        if not cleaned_index:
            raise ValueError("SearchQuery.index must be a non-empty string.")
        if self.limit < 1:
            raise ValueError(f"SearchQuery.limit must be >= 1, got {self.limit}.")
        if self.page < 1:
            raise ValueError(f"SearchQuery.page must be >= 1, got {self.page}.")
        if self.mode not in ("default", "hybrid"):
            raise ValueError(
                f"Invalid SearchQuery.mode {self.mode!r}; expected 'default' or 'hybrid'."
            )
        if self.rrf_k < 1:
            raise ValueError(f"SearchQuery.rrf_k must be >= 1, got {self.rrf_k}.")
        normalized_orders: list[tuple[str, Literal["asc", "desc"]]] = []
        for field_name, direction in self.order_by:
            norm_dir = direction.strip().lower()
            if norm_dir not in ("asc", "desc"):
                raise ValueError(f"Invalid sort direction {direction!r}; expected 'asc' or 'desc'.")
            if not field_name or not field_name.strip():
                raise ValueError("Sort field name must be a non-empty string.")
            normalized_orders.append((field_name.strip(), norm_dir))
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
        # PostgreSQL text can't hold a NUL character, and it is never part of a word.
        object.__setattr__(self, "query", self.query.replace("\0", " "))
        object.__setattr__(self, "filters", _json_filters(self.filters))
        object.__setattr__(self, "order_by", tuple(normalized_orders))
        object.__setattr__(self, "vector", normalized_vec)
        object.__setattr__(self, "facets", tuple(f.strip() for f in self.facets if f.strip()))


@runtime_checkable
class SearchEngine(Protocol):
    """Backend-agnostic protocol implemented by all Karu search engines.

    A document's ``id`` is the key that ``delete()`` receives. Store documents as
    ``karu.search.to_json_document()`` returns them, so a query's filters match.
    """

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None: ...

    async def delete(self, index: str, ids: Sequence[str]) -> None: ...

    async def flush(self, index: str) -> None: ...

    async def search(self, query: SearchQuery) -> SearchResult: ...

    async def status(self) -> dict[str, Any]: ...


def _index_name_of(target: Any) -> str:
    name = str(target.searchable_as()).strip()
    if not name:
        owner = target if isinstance(target, type) else type(target)
        raise ValueError(f"{owner.__qualname__}.searchable_as() returned an empty index name.")
    return name


def resolve_index_name(index_or_model: str | type[Any] | Searchable) -> str:
    """Resolve an index name from a string, ``Searchable`` instance, or model class."""
    if isinstance(index_or_model, str):
        cleaned = index_or_model.strip()
        if not cleaned:
            raise ValueError("Search index name must be a non-empty string.")
        return cleaned
    if isinstance(index_or_model, type):
        declared = inspect.getattr_static(index_or_model, "searchable_as", None)
        if declared is not None:
            if not isinstance(declared, (classmethod, staticmethod)):
                raise TypeError(
                    f"{index_or_model.__qualname__}.searchable_as() must be a classmethod, so the "
                    "index name is known without an instance."
                )
            return _index_name_of(index_or_model)
        for fallback_attr in ("__search_index__", "__table__", "__tablename__"):
            val = getattr(index_or_model, fallback_attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return index_or_model.__name__.lower()
    if isinstance(index_or_model, Searchable):
        return _index_name_of(index_or_model)
    raise TypeError(
        f"Expected index name str, Searchable instance, or model class; got {index_or_model!r}."
    )


class _SearchDocument(dict[str, Any]):
    """A document that knows which of its fields search text doesn't match."""

    __slots__ = ("unsearched",)

    def __init__(self, fields: Mapping[str, Any], unsearched: frozenset[str]) -> None:
        super().__init__(fields)
        self.unsearched = unsearched


def without_private_fields(model_cls: type[Any], document: Mapping[str, Any]) -> dict[str, Any]:
    """Copy ``document`` without ``model_cls``'s hidden and encrypted fields (or their columns)."""
    private = private_names(model_cls)
    return {key: value for key, value in document.items() if key not in private}


def _comparable(value: Any) -> Any:
    """Give equal values one JSON form, and one that sorts: plain numbers and UTC times."""
    if hasattr(value, "tolist"):  # NumPy arrays and numbers
        value = value.tolist()
    if isinstance(value, Decimal):
        # The size limit is that of a float: int() would write out all zeros of 1E+999999999.
        is_whole = (
            value.is_finite() and value.adjusted() < 308 and value == value.to_integral_value()
        )
        value = int(value) if is_whole else float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC)
    if isinstance(value, Mapping) and not isinstance(value, dict):
        return value if hasattr(value, "__karu_json__") else dict(value)
    return value


def _with_sorted_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _with_sorted_keys(value[key]) for key in sorted(value)}
    return [_with_sorted_keys(item) for item in value] if isinstance(value, list) else value


def to_json_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """Convert ``document`` to the JSON values that engines store and compare.

    Query filters go through the same conversion, so a ``UUID`` or ``Decimal`` filter matches.
    Keys are sorted, because SQLite compares objects as text.
    """
    return _with_sorted_keys(decode_json(encode_json(document, convert=_comparable)))


def _json_filters(filters: Mapping[str, Any]) -> dict[str, Any]:
    converted = to_json_document(filters)
    # Unset, hidden and NaN values have no JSON form. Ignoring the filter would match documents
    # that it should leave out.
    unusable = [name for name in filters if filters[name] is not converted.get(name) is None]
    if unusable:
        raise ValueError(f"Search filters without a usable value: {sorted(unusable)}.")
    if converted.get("id") is not None:
        converted["id"] = str(converted["id"])  # as extract_document() stores it
    return converted


def extract_document(
    item: Searchable | Mapping[str, Any], *, model_cls: type[Any] | None = None
) -> dict[str, Any]:
    """Return the document of a ``Searchable`` or mapping, with its key as a text ``id``.

    A model's hidden and encrypted fields are dropped from its document,
    and the document's ``id`` is always the key it is removed by. ``model_cls`` is the registered
    class that ``item`` is indexed as, when that isn't its own.
    """
    if isinstance(item, Searchable):
        cls = model_cls or type(item)
        doc_id = str(cls.search_key(item)).strip()
        if not doc_id:
            raise ValueError(f"{type(item).__qualname__}.search_key() returned an empty key.")
        raw = cls.to_searchable_array(item)
        if not isinstance(raw, Mapping):
            raise TypeError(
                f"{type(item).__qualname__}.to_searchable_array() must return a mapping."
            )
        unsearched = frozenset(declared_names(cls, "__search_filter_only__"))
        if missing := unsearched - raw.keys() - {"id"}:
            raise ValueError(
                f"{cls.__qualname__}.__search_filter_only__ names fields that "
                f"to_searchable_array() doesn't return: {sorted(missing)}."
            )
        doc = without_private_fields(type(item), without_private_fields(cls, raw))
    elif isinstance(item, Mapping):
        doc = dict(item)
        unsearched = item.unsearched if isinstance(item, _SearchDocument) else frozenset()
        raw_id = doc.get("id")
        doc_id = str(raw_id).strip() if raw_id is not None else ""
        if not doc_id:
            raise ValueError("Search document mapping must include a non-empty 'id' field.")
    else:
        raise TypeError(f"Expected Searchable or mapping, got {type(item).__qualname__}.")
    fields = {**doc, "id": doc_id}
    return _SearchDocument(fields, unsearched) if unsearched else fields


def flatten_searchable_text(doc: Mapping[str, Any], *, vector_field: str) -> str:
    """Join the text and numbers of a document, except embeddings, for full-text search."""
    parts: list[str] = []

    def _collect(val: Any) -> None:
        if val is None or isinstance(val, bool) or getattr(type(val), "__karu_hidden__", False):
            return
        if isinstance(val, str):
            if stripped := val.strip():
                parts.append(stripped)
        elif isinstance(val, (int, float, Decimal)):
            parts.append(str(val))
        elif isinstance(val, Mapping):
            for key, item in val.items():
                if key != vector_field:
                    _collect(item)
        elif isinstance(val, Sequence) and not isinstance(val, (bytes, bytearray)):
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
                return
            for item in val:
                _collect(item)

    skipped = doc.unsearched if isinstance(doc, _SearchDocument) else frozenset()
    _collect({key: value for key, value in doc.items() if key not in skipped})
    return " ".join(parts)
