"""SQL-backed DatabaseSearchEngine and search_documents table migration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from karu import date as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu.search.engines_memory import (
    _compute_facets,
    _matches_filters,
    _sort_scored_rows,
    _validate_table_name,
)
from karu.search.types import (
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
)

__all__ = [
    "DatabaseSearchEngine",
    "create_search_documents_table",
    "search_documents_migration",
]

_SQL_SORTABLE_COLUMNS = frozenset({"doc_id", "updated_at"})


async def create_search_documents_table(schema: Any, *, table: str = "search_documents") -> None:
    """Create the ``search_documents`` table for ``DatabaseSearchEngine``."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _bp(bp: Any) -> None:
        bp.string("index_name", 191)
        bp.string("doc_id", 191)
        bp.text("body_text")
        bp.text("payload_json")
        bp.timestamp_tz("updated_at")
        bp.primary("index_name", "doc_id")
        bp.index("index_name")

    await schema.create(tbl, _bp)


def search_documents_migration(
    *,
    name: str = "0000_create_search_documents_table",
    table: str = "search_documents",
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_documents``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_search_documents_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class _SqlSearchEngineBase:
    """Shared SQL table-operation base for DatabaseSearchEngine and PgVectorSearchEngine."""

    def __init__(self, db_or_app: Any, *, table: str) -> None:
        self._db_or_app = db_or_app
        self._table = _validate_table_name(table)

    def _db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        await (
            self._db()
            .table(self._table)
            .where("index_name", index)
            .where_in("doc_id", id_list)
            .delete()
        )

    async def flush(self, index: str) -> None:
        await self._db().table(self._table).where("index_name", index).delete()


class DatabaseSearchEngine(_SqlSearchEngineBase):
    """SQL-backed search engine using ``Query.where_full_text`` (lazy ``karu.db`` import)."""

    def __init__(
        self,
        db_or_app: Any,
        *,
        table: str = "search_documents",
        language: str = "english",
    ) -> None:
        super().__init__(db_or_app, table=table)
        self._language = language

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        now = karu_date.now()
        rows: list[dict[str, Any]] = []
        for raw in documents:
            doc_id, doc = extract_document(raw)
            rows.append(
                {
                    "index_name": index,
                    "doc_id": doc_id,
                    "body_text": flatten_searchable_text(doc),
                    "payload_json": encode_json_str(doc),
                    "updated_at": now,
                }
            )
        await (
            self._db()
            .table(self._table)
            .upsert(
                rows,
                ("index_name", "doc_id"),
                ("body_text", "payload_json", "updated_at"),
            )
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        q = self._db().table(self._table).where("index_name", query.index)
        if query.query.strip():
            q = q.where_full_text("body_text", query.query.strip(), language=self._language)

        can_push_pagination = (
            not query.filters
            and not query.facets
            and all(col in _SQL_SORTABLE_COLUMNS for col, _ in query.order_by)
        )
        if can_push_pagination:
            total = await q.count()
            offset = (query.page - 1) * query.limit
            ordered_q = q
            if query.order_by:
                for col, direction in query.order_by:
                    ordered_q = ordered_q.order_by(col, direction)
                if not any(col == "doc_id" for col, _ in query.order_by):
                    ordered_q = ordered_q.order_by("doc_id", "asc")
            else:
                ordered_q = ordered_q.order_by("doc_id", "asc")
            rows = await ordered_q.limit(query.limit).offset(offset).get()
            hits = tuple(
                SearchHit(
                    id=str(row["doc_id"]),
                    document=dict(decode_json(str(row["payload_json"]))),
                )
                for row in rows
            )
            return SearchResult(hits=hits, total=total, page=query.page, per_page=query.limit)

        all_rows = await q.order_by("doc_id", "asc").get()
        matched: list[tuple[str, dict[str, Any], float | None]] = []
        for row in all_rows:
            doc = dict(decode_json(str(row["payload_json"])))
            if query.filters and not _matches_filters(doc, query.filters):
                continue
            matched.append((str(row["doc_id"]), doc, None))

        facets = _compute_facets([m[1] for m in matched], query.facets) if query.facets else {}
        ordered = _sort_scored_rows(matched, query.order_by, has_score=False)
        total = len(ordered)
        start = (query.page - 1) * query.limit
        page_rows = ordered[start : start + query.limit]
        hits = tuple(SearchHit(id=doc_id, document=doc) for doc_id, doc, _ in page_rows)
        return SearchResult(
            hits=hits,
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def status(self) -> dict[str, Any]:
        db = self._db()
        return {
            "engine": "database",
            "healthy": True,
            "table": self._table,
            "dialect": db.dialect.name,
        }
