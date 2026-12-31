"""Database-backed cache store compatible with SQLite and PostgreSQL."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from itertools import batched
from typing import TYPE_CHECKING, Any

from karu._internal.protocols import Clock
from karu._internal.strings import bounded_key
from karu.cache.store import (
    BaseEnvelopeStore,
    Envelope,
    EnvelopeChange,
    encode_envelope_str,
    live_envelope,
    make_envelope,
)
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import UniqueViolationError, missing_table_hint
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema

if TYPE_CHECKING:
    from karu.migrate import Migration

__all__ = ["DatabaseStore", "cache_migration", "create_cache_tables"]

_CONTENTION_RETRIES = 16
_KEYS_PER_QUERY = 500  # SQLite limits how many parameters one statement can have


async def create_cache_tables(
    schema: Schema,
    *,
    table: str = "cache",
    locks_table: str = "cache_locks",
) -> None:
    """Create the cache and cache_locks tables if they do not already exist."""
    tbl = validate_identifier(table)
    locks = validate_identifier(locks_table)
    if not await schema.has_table(tbl):

        def _cache_bp(bp: Blueprint) -> None:
            bp.string("key", 255).primary()
            bp.text("value")
            bp.float_("expiration").nullable().index()

        await schema.create(tbl, _cache_bp)
    if not await schema.has_table(locks):

        def _locks_bp(bp: Blueprint) -> None:
            bp.string("key", 255).primary()
            bp.string("owner", 255)
            bp.float_("expiration").index()

        await schema.create(locks, _locks_bp)


def cache_migration(
    *,
    name: str = "0000_create_cache_tables",
    table: str = "cache",
    locks_table: str = "cache_locks",
) -> Migration:
    """Return a forward-only ``Migration`` creating the cache and cache_locks tables."""
    from karu.migrate import Migration

    tbl = validate_identifier(table)
    locks = validate_identifier(locks_table)

    async def _up(schema: Schema) -> None:
        await create_cache_tables(schema, table=tbl, locks_table=locks)

    return Migration(name=name, up=_up)


class DatabaseStore(BaseEnvelopeStore):
    """Async SQL cache store supporting atomic add, CAS, increment, and locks.

    It uses the app's own connection, so inside ``db.transaction()`` its writes and locks belong
    to that transaction: others see them on commit, and a rollback undoes them.
    """

    def __init__(
        self,
        db: DB,
        *,
        table: str = "cache",
        locks_table: str = "cache_locks",
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._table = validate_identifier(table)
        self._locks_table = validate_identifier(locks_table)
        self._clock = clock

    async def _hint[T](self, op: Awaitable[T]) -> T:
        hint = (
            f"Cache table missing ({self._table}/{self._locks_table}); "
            "call `await create_cache_tables(schema)` in a migration."
        )
        with missing_table_hint([self._table, self._locks_table], hint):
            return await op

    async def get_envelope(self, key: str) -> Envelope | None:
        # Expired rows are left for prune(): deleting here could hit a newer value.
        row = await self._hint(
            self._db.table(self._table)
            .select("value")
            .where("key", bounded_key(key))
            .use_writer()
            .first()
        )
        return self._live(row)

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        columns = {key: bounded_key(key) for key in keys}
        found: dict[str, Envelope | None] = {}
        for batch in batched(columns.values(), _KEYS_PER_QUERY):
            query = self._db.table(self._table).select("key", "value").where_in("key", batch)
            rows = await self._hint(query.use_writer().get())
            found.update((row["key"], self._live(row)) for row in rows)
        envelopes = {key: found.get(column) for key, column in columns.items()}
        return {key: None if env is None else env.value for key, env in envelopes.items()}

    def _live(self, row: Mapping[str, Any] | None) -> Envelope | None:
        return live_envelope(None if row is None else row["value"], self._now())

    @staticmethod
    def _columns(envelope: Envelope) -> dict[str, Any]:
        return {"value": encode_envelope_str(envelope), "expiration": envelope.hard_expiry()}

    async def put_envelope(self, key: str, envelope: Envelope) -> bool:
        await self._upsert({key: envelope})
        return True

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        now = self._now()
        await self._upsert({key: make_envelope(value, ttl, now) for key, value in values.items()})
        return True

    async def _upsert(self, envelopes: Mapping[str, Envelope]) -> None:
        rows = [{"key": bounded_key(key), **self._columns(env)} for key, env in envelopes.items()]
        rows.sort(key=lambda row: row["key"])  # one order, so that two batches can't deadlock
        for batch in batched(rows, _KEYS_PER_QUERY):
            await self._hint(
                self._db.table(self._table).upsert(batch, ["key"], ["value", "expiration"])
            )

    async def update_envelope(self, key: str, change: EnvelopeChange) -> bool:
        return await self._hint(self._change_row(bounded_key(key), change))

    async def _change_row(self, key: str, change: EnvelopeChange) -> bool:
        for _ in range(_CONTENTION_RETRIES):
            try:
                async with self._db.transaction():
                    row = await self._lock_row(key)
                    current = self._live(row)
                    new = change(current)
                    if new is current:
                        return False
                    table = self._db.table(self._table)
                    if new is None:
                        await table.where("key", key).delete()
                    elif row is None:
                        await table.insert({"key": key, **self._columns(new)})
                    else:
                        await table.where("key", key).update(self._columns(new))
                    return True
            except UniqueViolationError:
                continue  # another writer inserted the row first: look at what it wrote
        raise RuntimeError(
            f"Failed to update cache key {key!r} after {_CONTENTION_RETRIES} contention retries."
        )

    async def _lock_row(self, key: str) -> Mapping[str, Any] | None:
        """Read the row for ``key`` so that no other transaction can change it."""
        if self._db.dialect.name == "postgresql":
            query = self._db.table(self._table).select("value").where("key", key)
            row: Mapping[str, Any] | None = await query.lock_for_update().first()
            return row
        # SQLite can't upgrade a read to a write once another writer got in, so write first.
        return await self._db.select_first(
            f'UPDATE "{self._table}" SET "key" = "key" WHERE "key" = :key RETURNING value',  # noqa: S608
            {"key": key},
            force_writer=True,
        )

    async def forget(self, key: str) -> bool:
        deleted = await self._hint(
            self._db.table(self._table).where("key", bounded_key(key)).delete()
        )
        return int(deleted) > 0

    async def flush(self) -> int:
        return max(0, int(await self._hint(self._db.table(self._table).delete())))

    async def prune(self) -> int:
        now = self._now()
        r1 = await self._hint(
            self._db.table(self._table)
            .where_not_null("expiration")
            .where("expiration", "<=", now)
            .delete()
        )
        r2 = await self._hint(
            self._db.table(self._locks_table).where("expiration", "<=", now).delete()
        )
        return max(0, int(r1)) + max(0, int(r2))

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        now, name = self._now(), bounded_key(name)
        exp = now + max(0.0, float(ttl_seconds))
        tbl = self._locks_table
        sql = (
            f'INSERT INTO "{tbl}" ("key", "owner", "expiration") '  # noqa: S608
            "VALUES (:key, :owner, :expiration) "
            'ON CONFLICT ("key") DO UPDATE '
            'SET "owner" = EXCLUDED."owner", "expiration" = EXCLUDED."expiration" '
            f'WHERE "{tbl}"."expiration" <= :now'
        )
        res = await self._hint(
            self._db.exec(sql, {"key": name, "owner": owner, "expiration": exp, "now": now})
        )
        return res.rowcount == 1

    async def release_lock(self, name: str, owner: str) -> bool:
        deleted = await self._hint(
            self._db.table(self._locks_table)
            .where("key", bounded_key(name))
            .where("owner", owner)
            .delete()
        )
        return int(deleted) > 0

    async def force_release_lock(self, name: str) -> None:
        await self._hint(self._db.table(self._locks_table).where("key", bounded_key(name)).delete())
