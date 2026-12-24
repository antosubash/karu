"""Saved conversations in the app's SQLite or PostgreSQL database."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager
from datetime import datetime
from typing import Any

from pydantic import ConfigDict, TypeAdapter
from pydantic_ai.conversation_store import (
    ConversationConflict,
    ConversationDetails,
    ConversationEntry,
    ConversationRecord,
    ConversationStore,
)
from pydantic_ai.messages import ModelMessage

from karu import dates as karu_dates
from karu._internal.json import decode_json, encode_json_str
from karu._internal.strings import validate_sql_identifier

__all__ = ["DatabaseConversationStore"]

# Messages and records can carry bytes, which JSON can only hold as base64.
_BYTES_AS_BASE64 = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")
_MESSAGES: TypeAdapter[ModelMessage] = TypeAdapter(ModelMessage, config=_BYTES_AS_BASE64)
# In a tuple, because Pydantic takes no config for a dataclass on its own.
_RECORDS: TypeAdapter[tuple[ConversationRecord]] = TypeAdapter(
    tuple[ConversationRecord], config=_BYTES_AS_BASE64
)
_WHOLE_HISTORY = 2**31 - 1


def _dump_metadata(metadata: Mapping[str, Any] | None) -> str | None:
    return None if metadata is None else encode_json_str(metadata)


def _record_from_row(row: Mapping[str, Any]) -> ConversationRecord:
    [record] = _RECORDS.validate_json(row["record_json"])
    record.title = row["title"]
    record.metadata = None if row["metadata_json"] is None else decode_json(row["metadata_json"])
    return record


def _entry_from_row(row: Mapping[str, Any]) -> ConversationEntry:
    message = _MESSAGES.validate_json(row["message_json"])
    return ConversationEntry(id=row["id"], parent_id=row["parent_id"], message=message)


class DatabaseConversationStore(ConversationStore):
    """A Pydantic AI ``ConversationStore`` on Karu's database (needs ``conversations_migration()``).

    Every message is one row, and a fork shares the rows before the point it forked at. A
    conversation and its forks form a *family*. Deleting a conversation also deletes the messages
    that no other member of its family still reaches.
    """

    def __init__(
        self,
        db: Any,
        *,
        conversations_table: str = "ai_conversations",
        messages_table: str = "ai_messages",
    ) -> None:
        self._db_or_app = db
        self._conversations = validate_sql_identifier(conversations_table)
        self._messages = validate_sql_identifier(messages_table)

    @property
    def _db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    def _records_query(self) -> Any:
        return self._db.table(self._conversations).use_writer()

    def _messages_query(self) -> Any:
        return self._db.table(self._messages).use_writer()

    def _migration_hint(self) -> AbstractContextManager[None]:
        from karu.db.errors import missing_table_hint

        tables = (self._conversations, self._messages)
        return missing_table_hint(
            tables,
            f"AI conversation tables missing ({', '.join(tables)}); "
            "add `conversations_migration()` to Options.migrations.",
        )

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[None]:
        with self._migration_hint():
            async with self._db.transaction():
                yield

    async def read_record(self, conversation_id: str) -> ConversationRecord | None:
        with self._migration_hint():
            row = await self._records_query().where("id", conversation_id).first()
        return None if row is None else _record_from_row(row)

    async def read_records(
        self, *, scope: str | None = None, limit: int | None = None
    ) -> Sequence[ConversationRecord]:
        query = self._records_query().order_by("updated_at", "desc").order_by("id", "desc")
        if scope is not None:
            query = query.where("scope", scope)
        if limit is not None:
            query = query.limit(limit)
        with self._migration_hint():
            return [_record_from_row(row) for row in await query.get()]

    async def revisions_before(self, before: datetime) -> list[tuple[str, str]]:
        """The id and revision of every conversation last saved before ``before``."""
        query = self._records_query().select("id", "revision").where("updated_at", "<", before)
        with self._migration_hint():
            return [(row["id"], row["revision"]) for row in await query.get()]

    async def write_record(
        self,
        record: ConversationRecord,
        *,
        new_entries: Sequence[ConversationEntry] = (),
        expected_revision: str | None,
    ) -> None:
        conversation_id = record.conversation_id
        values = {
            "scope": record.scope,
            "revision": record.revision,
            "record_json": _RECORDS.dump_json((record,)).decode(),
            # The app's clock, which pruning compares it with, not the library's wall clock.
            "updated_at": karu_dates.now(),
        }
        async with self._transaction():
            anchor = new_entries[0].parent_id if new_entries else record.head_id
            if expected_revision is None:
                await self._insert_record(record, {**values, "family": record.revision})
                family = await self._join_family(record, anchor)
            else:
                # The conversation row comes first here and in a delete, so they can't deadlock.
                changed = await (
                    self._db.table(self._conversations)
                    .where("id", conversation_id)
                    .where("revision", expected_revision)
                    .update(values)
                )
                if changed != 1:
                    raise ConversationConflict(conversation_id)
                family = await self._stored_family(conversation_id, anchor)
            if new_entries:
                await self._db.table(self._messages).insert_many(
                    [
                        {
                            "id": entry.id,
                            "parent_id": entry.parent_id,
                            "family": family,
                            "message_json": _MESSAGES.dump_json(entry.message).decode(),
                        }
                        for entry in new_entries
                    ]
                )

    async def _join_family(self, record: ConversationRecord, anchor: str | None) -> str:
        """The family of a new conversation: its own, or that of the message it forks from."""
        if anchor is None:
            return record.revision
        # The lock keeps a concurrent delete from releasing the message before this commits.
        row = await self._messages_query().where("id", anchor).lock_for_update().first()
        if row is None:
            raise ConversationConflict(record.conversation_id)
        await (
            self._db.table(self._conversations)
            .where("id", record.conversation_id)
            .update({"family": row["family"]})
        )
        return row["family"]

    async def _lock_record(self, conversation_id: str, revision: str) -> dict[str, Any]:
        """Lock and return a conversation's row, or raise when it no longer has ``revision``."""
        # A write instead of SELECT ... FOR UPDATE, because SQLite can't upgrade a read
        # transaction to a write one while another connection writes.
        changed = await (
            self._db.table(self._conversations)
            .where("id", conversation_id)
            .where("revision", revision)
            .update({"revision": revision})
        )
        row = await self._records_query().where("id", conversation_id).first()
        if changed != 1 or row is None:
            raise ConversationConflict(conversation_id)
        return row

    async def _stored_family(self, conversation_id: str, anchor: str | None) -> str:
        """The family of a stored conversation, checking that the message it builds on exists."""
        if anchor is not None and not await self._messages_query().where("id", anchor).exists():
            raise ConversationConflict(conversation_id)
        row = await self._records_query().where("id", conversation_id).first()
        return row["family"]

    async def _insert_record(self, record: ConversationRecord, values: dict[str, Any]) -> None:
        from karu.db.errors import UniqueViolationError

        row = {
            "id": record.conversation_id,
            "title": record.title,
            "metadata_json": _dump_metadata(record.metadata),
            **values,
        }
        try:
            async with self._db.transaction():  # a savepoint, so a duplicate id can be reported
                await self._db.table(self._conversations).insert(row)
        except UniqueViolationError as exc:
            raise ConversationConflict(record.conversation_id) from exc

    async def write_details(
        self,
        conversation_id: str,
        details: ConversationDetails,
        *,
        expected_revision: str,
        expected: ConversationDetails | None = None,
    ) -> ConversationRecord:
        async with self._transaction():
            record = _record_from_row(await self._lock_record(conversation_id, expected_revision))
            if any(getattr(record, key) != value for key, value in (expected or {}).items()):
                raise ConversationConflict(conversation_id)
            changes: dict[str, Any] = {}
            if "title" in details:
                changes["title"] = record.title = details["title"]
            if "metadata" in details:
                record.metadata = details["metadata"]
                changes["metadata_json"] = _dump_metadata(record.metadata)
            if changes:
                await (
                    self._db.table(self._conversations).where("id", conversation_id).update(changes)
                )
        return record

    async def delete_record(self, conversation_id: str, *, expected_revision: str) -> None:
        async with self._transaction():
            row = await self._lock_record(conversation_id, expected_revision)
            await self._db.table(self._conversations).where("id", conversation_id).delete()
            await self._delete_unreachable(row["family"])

    async def _delete_unreachable(self, family: str) -> None:
        """Delete the family's messages that none of its remaining conversations reaches."""
        # Locking the messages first makes a concurrent fork either finish before the records are
        # read, or find the message it forks from gone.
        locked = await self._family_messages(family, lock=True)
        rows = await self._records_query().where("family", family).get()
        if not rows:
            await self._db.table(self._messages).where("family", family).delete()
            return
        # Read again: a save that finished meanwhile can have moved a head to a newer message.
        parents = {row["id"]: row["parent_id"] for row in await self._family_messages(family)}
        reachable: set[str] = set()
        for record in map(_record_from_row, rows):
            for tip in (record.head_id, *record.branches):
                entry = tip
                while entry is not None and entry not in reachable:
                    reachable.add(entry)
                    entry = parents.get(entry)
        unreachable = [row["id"] for row in locked if row["id"] not in reachable]
        for start in range(0, len(unreachable), 500):
            batch = unreachable[start : start + 500]
            await self._db.table(self._messages).where_in("id", batch).delete()

    async def _family_messages(self, family: str, *, lock: bool = False) -> list[dict[str, Any]]:
        query = self._messages_query().select("id", "parent_id").where("family", family)
        return await (query.order_by("id").lock_for_update() if lock else query).get()

    async def read_entry(self, entry_id: str) -> ConversationEntry:
        with self._migration_hint():
            row = await self._messages_query().where("id", entry_id).first()
        if row is None:
            raise LookupError(entry_id)
        return _entry_from_row(row)

    async def read_history(
        self, head_id: str | None, *, limit: int | None = None
    ) -> list[ConversationEntry]:
        """The entries up to ``head_id``, oldest first, read in one query."""
        if head_id is None or limit == 0:
            return []
        table = self._messages
        sql = f"""
            WITH RECURSIVE history (id, parent_id, message_json, depth) AS (
                SELECT id, parent_id, message_json, 1 FROM {table} WHERE id = :head
                UNION ALL
                SELECT m.id, m.parent_id, m.message_json, history.depth + 1
                FROM {table} m JOIN history ON m.id = history.parent_id
                WHERE history.depth < :depth
            )
            SELECT id, parent_id, message_json FROM history ORDER BY depth DESC
        """  # noqa: S608 - the table name is a validated identifier
        depth = _WHOLE_HISTORY if limit is None else limit
        with self._migration_hint():
            rows = await self._db.select(sql, {"head": head_id, "depth": depth}, force_writer=True)
        if not rows or (len(rows) < depth and rows[0]["parent_id"] is not None):
            raise LookupError(head_id)
        return [_entry_from_row(row) for row in rows]
