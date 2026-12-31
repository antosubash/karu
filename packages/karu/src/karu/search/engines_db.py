"""SQL-backed DatabaseSearchEngine and search_documents table migration."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from karu import dates
from karu._internal.json import decode_json
from karu._internal.scope import require_app
from karu._internal.strings import validate_sql_identifier
from karu.search.engines_memory import count_facet
from karu.search.types import (
    SearchError,
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
    to_json_document,
)

if TYPE_CHECKING:
    from karu.app import App
    from karu.db.connection import DB
    from karu.db.types import RawExpr

__all__ = [
    "DatabaseSearchEngine",
    "SqlSearchEngine",
    "create_documents_table",
    "create_search_documents_table",
    "search_documents_migration",
]

# PostgreSQL refuses a text search vector over 1 MB, and SQLite a statement with over 32,766 values.
_MAX_BODY_CHARS = 200_000
_ROWS_PER_UPSERT = 500


async def create_documents_table(
    schema: Any, table: str, *, language: str, dimensions: int | None = None
) -> None:
    """Create a table of search documents, with an ``embedding`` when ``dimensions`` is given."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    lang = validate_sql_identifier(language, label="text search language")
    if await schema.has_table(tbl):
        return

    def _bp(bp: Any) -> None:
        bp.string("index_name", 191)
        bp.string("doc_id", 191)
        bp.text("body_text")
        bp.jsonb("payload_json")
        if dimensions is not None:
            bp.vector("embedding", dimensions)
        bp.timestamp_tz("updated_at")
        bp.primary("index_name", "doc_id")

    # All or nothing: has_table() would hide a table that is only half set up.
    async with schema.db.transaction():
        if dimensions is not None:
            await schema.ensure_vector_extension()
        await schema.create(tbl, _bp)
        if schema.db.dialect.name == "postgresql":
            # Stored, because ranking would otherwise parse the text of every match again.
            await schema.db.exec(
                f'ALTER TABLE "{tbl}" ADD COLUMN body_words tsvector '
                f"GENERATED ALWAYS AS (to_tsvector('{lang}', body_text)) STORED"
            )
            await schema.db.exec(
                f'CREATE INDEX "{tbl}_body_words_index" ON "{tbl}" USING gin (body_words)'
            )


async def create_search_documents_table(
    schema: Any, *, table: str = "search_documents", language: str = "english"
) -> None:
    """Create the ``search_documents`` table for ``DatabaseSearchEngine``."""
    await create_documents_table(schema, table, language=language)


def search_documents_migration(
    *,
    name: str = "0000_create_search_documents_table",
    table: str = "search_documents",
    language: str = "english",
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_documents``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_search_documents_table(schema, table=tbl, language=language)

    return Migration(name=name, up=_up)


class SqlSearchEngine:
    """Everything but ranking, for the engines that keep documents in a table."""

    def __init__(
        self,
        db_or_app: App | DB | None = None,
        *,
        table: str,
        language: str,
        vector_field: str = "embedding",
    ) -> None:
        self._db_or_app = db_or_app
        self._table = validate_sql_identifier(table, label="search table identifier")
        self._language = validate_sql_identifier(language, label="text search language")
        self._vector_field = vector_field

    def _db(self) -> Any:
        if self._db_or_app is None:
            return require_app(f"karu.search.{type(self).__name__}").db
        return getattr(self._db_or_app, "db", self._db_or_app)

    def _documents(self, index: str) -> Any:
        return self._db().table(self._table).where("index_name", index)

    async def _extra_columns(self, doc: dict[str, Any], body_text: str) -> dict[str, Any]:
        """Take the values of columns that only this engine's table has out of ``doc``."""
        del doc, body_text
        return {}

    async def _extra_columns_batch(
        self, items: Sequence[tuple[dict[str, Any], str]]
    ) -> list[dict[str, Any]]:
        """Compute extra columns for a batch of ``(doc, body_text)`` pairs."""
        return [await self._extra_columns(doc, body_text) for doc, body_text in items]

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        from karu.db.types import JSON

        now = dates.now()
        # A dict keeps the last document of a repeated id: PostgreSQL can't upsert one row twice.
        deduped = list({d["id"]: d for d in map(extract_document, documents)}.items())
        for chunk in itertools.batched(deduped, _ROWS_PER_UPSERT):
            pairs = [
                (doc, flatten_searchable_text(doc, vector_field=self._vector_field))
                for _, doc in chunk
            ]
            extras = await self._extra_columns_batch(pairs)
            batch: list[dict[str, Any]] = []
            for (doc_id, _), (doc, body_text), extra_columns in zip(
                chunk, pairs, extras, strict=True
            ):
                batch.append(
                    {
                        "index_name": index,
                        "doc_id": doc_id,
                        "body_text": body_text[:_MAX_BODY_CHARS],
                        "payload_json": JSON(to_json_document(doc)),
                        "updated_at": now,
                        **extra_columns,
                    }
                )
            key = ("index_name", "doc_id")
            changed = [column for column in batch[0] if column not in key]
            await self._db().table(self._table).upsert(batch, key, changed)

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if id_list:
            await self._documents(index).where_in("doc_id", id_list).delete()

    async def flush(self, index: str) -> None:
        await self._documents(index).delete()

    def _matching_text(self, matches: Any, text: str) -> Any:
        """Keep the documents that contain every word of ``text``."""
        from karu.search import _sql

        condition = _sql.text_match(self._db().dialect.name, text, self._language)
        return matches.where_raw(condition.sql, condition.params)

    async def _page(
        self, query: SearchQuery, matches: Any, *, score: RawExpr, rank: Callable[[Any], Any]
    ) -> SearchResult:
        """Filter ``matches`` and return the requested page.

        ``score`` selects the ``score`` column, and ``rank`` orders the best matches first unless
        the query has its own ``order_by``.
        """
        from karu.db.types import JSON, raw
        from karu.search import _sql

        dialect = self._db().dialect.name
        for position, (name, value) in enumerate(query.filters.items()):
            condition = _sql.field_filter(dialect, name, value, position)
            matches = matches.where_raw(condition.sql, condition.params)

        facets: dict[str, dict[str, int]] = {}
        for name in query.facets:
            values = await matches.select(*_sql.facet_columns(dialect, name)).distinct().get()
            facets[name] = count_facet(
                (decode_json(row["value"]), row["documents"])
                for row in values
                if row["value"] is not None
            )

        page = matches.select("doc_id", "payload_json", score, raw("count(*) OVER () AS _total"))
        if not query.order_by:
            page = rank(page)
        for position, (name, direction) in enumerate(query.order_by):
            for expression, way in _sql.field_order(dialect, name, direction, position):
                page = page.order_by(expression, way)
        offset = (query.page - 1) * query.limit
        rows = await page.order_by("doc_id").limit(query.limit).offset(offset).get()
        if rows:
            total = int(rows[0]["_total"])
        elif offset == 0:
            total = 0
        else:
            total = await matches.count()
        return SearchResult(
            hits=tuple(
                SearchHit(
                    id=row["doc_id"],
                    document=JSON.from_db_value(row["payload_json"]).value,
                    score=row["score"],
                )
                for row in rows
            ),
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def _every_document(self, query: SearchQuery, matches: Any) -> SearchResult:
        """Answer a query without a text or vector, which leaves nothing to rank by."""
        from karu.db.types import raw

        return await self._page(query, matches, score=raw("NULL AS score"), rank=lambda q: q)

    async def _table_status(self) -> dict[str, Any]:
        from karu.db.errors import DBError

        try:
            await self._db().table(self._table).exists()
        except DBError as exc:
            return {"healthy": False, "table": self._table, "error": str(exc)}
        return {"healthy": True, "table": self._table}


class DatabaseSearchEngine(SqlSearchEngine):
    """Full-text search in the app's own database, best matches first."""

    def __init__(
        self,
        db_or_app: App | DB | None = None,
        *,
        table: str = "search_documents",
        language: str = "english",
    ) -> None:
        super().__init__(db_or_app, table=table, language=language)

    async def search(self, query: SearchQuery) -> SearchResult:
        from karu.db.types import raw
        from karu.search import _sql

        if query.vector is not None:
            raise SearchError(
                "DatabaseSearchEngine can't search by vector; use PgVectorSearchEngine."
            )
        matches = self._documents(query.index)
        text = query.query.strip()
        if not text:
            return await self._every_document(query, matches)
        return await self._page(
            query,
            self._matching_text(matches, text),
            score=_sql.text_score(self._db().dialect.name, text, self._language),
            rank=lambda q: q.order_by(raw("score"), "desc"),
        )

    async def status(self) -> dict[str, Any]:
        return {
            "engine": "database",
            "dialect": self._db().dialect.name,
            **await self._table_status(),
        }
