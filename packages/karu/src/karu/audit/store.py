"""Audit trail stores (pure-stdlib MemoryAuditStore and lazy-DB DatabaseAuditStore)."""

from __future__ import annotations

import builtins
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from karu._internal.json import copy_value, decode_json, encode_json_str
from karu._internal.strings import validate_sql_identifier
from karu.audit.types import AuditAction, AuditEntry

__all__ = [
    "DatabaseAuditStore",
    "MemoryAuditStore",
    "audit_migration",
    "create_audit_table",
]


def _normalize_dt(value: Any) -> datetime:
    if isinstance(value, str):
        dt = datetime.fromisoformat(value)
    elif isinstance(value, datetime):
        dt = value
    else:
        raise TypeError(f"Expected datetime or ISO string for audit timestamp, got {value!r}.")
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class MemoryAuditStore:
    """In-memory audit store with zero optional dependencies."""

    __slots__ = ("_entries", "_next_id")

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []
        self._next_id: int = 1

    def entries(self) -> builtins.list[AuditEntry]:
        """Return a snapshot of all recorded entries in insertion order."""
        return list(self._entries)

    def clear(self) -> None:
        """Remove all recorded entries."""
        self._entries.clear()

    async def write(self, entries: Sequence[AuditEntry]) -> None:
        for entry in entries:
            assigned_id = entry.id if entry.id is not None else self._next_id
            if assigned_id >= self._next_id:
                self._next_id = assigned_id + 1
            self._entries.append(
                replace(
                    entry,
                    id=assigned_id,
                    changes=copy_value(entry.changes),
                    created_at=_normalize_dt(entry.created_at),
                )
            )

    async def list(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        action: str | None = None,
        user_id: str | None = None,
        request_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> builtins.list[AuditEntry]:
        if limit <= 0:
            return []
        start = max(offset, 0)
        since_utc = _normalize_dt(since) if since is not None else None
        until_utc = _normalize_dt(until) if until is not None else None
        matched: list[AuditEntry] = []
        for entry in reversed(self._entries):
            if entity_type is not None and entry.entity_type != entity_type:
                continue
            if entity_id is not None and entry.entity_id != entity_id:
                continue
            if action is not None and entry.action != action:
                continue
            if user_id is not None and entry.user_id != user_id:
                continue
            if request_id is not None and entry.request_id != request_id:
                continue
            if since_utc is not None and entry.created_at < since_utc:
                continue
            if until_utc is not None and entry.created_at > until_utc:
                continue
            matched.append(replace(entry, changes=copy_value(entry.changes)))
        return matched[start : start + limit]

    async def prune_before(self, moment: datetime) -> int:
        cutoff = _normalize_dt(moment)
        before = len(self._entries)
        self._entries = [e for e in self._entries if e.created_at >= cutoff]
        return before - len(self._entries)


async def create_audit_table(schema: Any, *, table: str = "audit_logs") -> None:
    """Create the ``audit_logs`` table with indexes for entity, actor, request, and time queries."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _audit_bp(bp: Any) -> None:
        bp.id()
        bp.string("entity_type", 255)
        bp.string("entity_id", 255)
        bp.string("action", 32)
        bp.text("changes_json")
        bp.string("user_id", 255).nullable()
        bp.string("request_id", 255).nullable()
        bp.timestamp_tz("created_at")
        bp.index(["entity_type", "entity_id"])
        bp.index("user_id")
        bp.index("request_id")
        bp.index("created_at")

    await schema.create(tbl, _audit_bp)


def audit_migration(
    *,
    name: str = "0000_create_audit_logs_table",
    table: str = "audit_logs",
) -> Any:
    """Return a forward-only ``Migration`` that creates the ``audit_logs`` table."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_audit_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class DatabaseAuditStore:
    """SQLite/PostgreSQL audit store backed by an ``audit_logs`` table.

    Accepts either a ``DB`` instance or a Karu ``App`` (resolving ``app.db`` on demand) and
    lazily imports ``karu.db`` inside async methods so base imports never load SQLAlchemy.
    Because writes go through ``db.table(...)``, calls inside ``after_flush_postexec``
    automatically join the active transaction and commit or roll back with the model changes.
    """

    def __init__(self, db: Any, *, table: str = "audit_logs") -> None:
        self._db_or_app = db
        self._table = validate_sql_identifier(table)

    def _resolve_db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    async def _hint[T](self, op: Any) -> T:
        from karu.db.errors import missing_table_hint

        hint = (
            f"Audit table missing ({self._table}); "
            "add `audit_migration()` to Options.migrations or call "
            "`await create_audit_table(schema)` in a migration."
        )
        with missing_table_hint([self._table], hint):
            result: T = await op
            return result

    async def write(self, entries: Sequence[AuditEntry]) -> None:
        if not entries:
            return
        rows = [
            {
                "entity_type": entry.entity_type,
                "entity_id": entry.entity_id,
                "action": entry.action,
                "changes_json": encode_json_str(entry.changes),
                "user_id": entry.user_id,
                "request_id": entry.request_id,
                "created_at": entry.created_at,
            }
            for entry in entries
        ]
        await self._hint(self._resolve_db().table(self._table).insert_many(rows))

    async def list(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        action: str | None = None,
        user_id: str | None = None,
        request_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> builtins.list[AuditEntry]:
        if limit <= 0:
            return []
        query = (
            self._resolve_db()
            .table(self._table)
            .select(
                "id",
                "entity_type",
                "entity_id",
                "action",
                "changes_json",
                "user_id",
                "request_id",
                "created_at",
            )
        )
        if entity_type is not None:
            query = query.where("entity_type", entity_type)
        if entity_id is not None:
            query = query.where("entity_id", entity_id)
        if action is not None:
            query = query.where("action", action)
        if user_id is not None:
            query = query.where("user_id", user_id)
        if request_id is not None:
            query = query.where("request_id", request_id)
        if since is not None:
            query = query.where("created_at", ">=", since)
        if until is not None:
            query = query.where("created_at", "<=", until)
        query = query.order_by("id", "desc").limit(limit).offset(max(offset, 0))
        rows: list[dict[str, Any]] = await self._hint(query.get())
        return [
            AuditEntry(
                id=int(row["id"]) if row.get("id") is not None else None,
                entity_type=str(row["entity_type"]),
                entity_id=str(row["entity_id"]),
                action=cast(AuditAction, str(row["action"])),
                changes=cast(dict[str, dict[str, Any]], decode_json(str(row["changes_json"]))),
                user_id=None if row.get("user_id") is None else str(row["user_id"]),
                request_id=None if row.get("request_id") is None else str(row["request_id"]),
                created_at=_normalize_dt(row["created_at"]),
            )
            for row in rows
        ]

    async def prune_before(self, moment: datetime) -> int:
        deleted: int = await self._hint(
            self._resolve_db().table(self._table).where("created_at", "<", moment).delete()
        )
        return deleted
