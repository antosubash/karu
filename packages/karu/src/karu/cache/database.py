"""Database-backed cache store compatible with SQLite and PostgreSQL."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from karu._internal.protocols import Clock
from karu.cache._window_sql import bump_window
from karu.cache.store import (
    BaseEnvelopeStore,
    Envelope,
    decode_envelope,
    encode_envelope_str,
    make_envelope,
    next_numeric,
    resolve_ttl_expiry,
    values_equal,
)
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import DBError, UniqueViolationError
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema

__all__ = ["DatabaseStore", "create_cache_tables"]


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


class DatabaseStore(BaseEnvelopeStore):
    """Async SQL cache store supporting atomic add, CAS, increment, and locks."""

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
        try:
            return await op
        except DBError as exc:
            msg = str(exc).lower()
            if ("no such table" in msg or "does not exist" in msg) and (
                self._table.lower() in msg or self._locks_table.lower() in msg
            ):
                raise DBError(
                    f"Cache table missing ({self._table}/{self._locks_table}); "
                    "call `await create_cache_tables(schema)` in a migration. "
                    f"Original error: {exc}"
                ) from exc
            raise

    async def _select_row(self, key: str, *, lock: bool = False) -> dict[str, Any] | None:
        query = self._db.table(self._table).select("value", "expiration").where("key", key)
        if lock and self._db.dialect.name == "postgresql":
            query = query.lock_for_update()
        else:
            query = query.use_writer()
        row: dict[str, Any] | None = await self._hint(query.first())
        return row

    async def get_envelope(self, key: str) -> Envelope | None:
        row = await self._select_row(key)
        if row is None:
            return None
        now = self._now()
        exp = row.get("expiration")
        if exp is not None and float(exp) <= now:
            await self.forget(key)
            return None
        env = decode_envelope(str(row["value"]))
        if env.is_expired(now):
            await self.forget(key)
            return None
        return env

    async def put_envelope(self, key: str, envelope: Envelope, ttl: float | None = None) -> bool:
        now = self._now()
        if ttl is not None and envelope.expires_at is None and envelope.stale_at is None:
            envelope = Envelope(value=envelope.value, expires_at=resolve_ttl_expiry(ttl, now))
        row = {
            "key": key,
            "value": encode_envelope_str(envelope),
            "expiration": envelope.hard_expiry(),
        }
        await self._hint(
            self._db.table(self._table).upsert([row], ["key"], ["value", "expiration"])
        )
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        now = self._now()
        env = make_envelope(value, ttl, now)
        await self._hint(
            self._db.table(self._table)
            .where("key", key)
            .where_not_null("expiration")
            .where("expiration", "<=", now)
            .delete()
        )
        try:
            async with self._db.transaction():
                await self._db.table(self._table).insert(
                    {
                        "key": key,
                        "value": encode_envelope_str(env),
                        "expiration": env.hard_expiry(),
                    }
                )
        except UniqueViolationError:
            return False
        return True

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        now = self._now()
        new_env = make_envelope(new_value, ttl, now)
        encoded = encode_envelope_str(new_env)
        exp = new_env.hard_expiry()
        async with self._db.transaction():
            row = await self._select_row(key, lock=True)
            current_env: Envelope | None = None
            if row is not None:
                row_exp = row.get("expiration")
                if row_exp is None or float(row_exp) > now:
                    decoded = decode_envelope(str(row["value"]))
                    if not decoded.is_expired(now):
                        current_env = decoded
            if not values_equal(None if current_env is None else current_env.value, expected):
                return False
            if row is None:
                try:
                    async with self._db.transaction():
                        await self._db.table(self._table).insert(
                            {"key": key, "value": encoded, "expiration": exp}
                        )
                except UniqueViolationError:
                    return False
                return True
            await (
                self._db.table(self._table)
                .where("key", key)
                .update({"value": encoded, "expiration": exp})
            )
            return True

    async def touch(self, key: str, ttl: float | None) -> bool:
        async with self._db.transaction():
            row = await self._select_row(key, lock=True)
            if row is None:
                return False
            now = self._now()
            row_exp = row.get("expiration")
            if row_exp is not None and float(row_exp) <= now:
                await self._db.table(self._table).where("key", key).delete()
                return False
            env = decode_envelope(str(row["value"]))
            if env.is_expired(now):
                await self._db.table(self._table).where("key", key).delete()
                return False
            updated = make_envelope(env.value, ttl, now)
            await (
                self._db.table(self._table)
                .where("key", key)
                .update(
                    {
                        "value": encode_envelope_str(updated),
                        "expiration": updated.hard_expiry(),
                    }
                )
            )
            return True

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        for _ in range(16):
            now = self._now()
            async with self._db.transaction():
                row = await self._select_row(key, lock=True)
                env: Envelope | None = None
                if row is not None:
                    row_exp = row.get("expiration")
                    if row_exp is None or float(row_exp) > now:
                        decoded = decode_envelope(str(row["value"]))
                        if not decoded.is_expired(now):
                            env = decoded
                value = next_numeric(None if env is None else env.value, amount)
                new_env = Envelope(
                    value=value,
                    expires_at=None if env is None else env.expires_at,
                    stale_at=None if env is None else env.stale_at,
                )
                encoded = encode_envelope_str(new_env)
                exp = new_env.hard_expiry()
                if row is None:
                    try:
                        async with self._db.transaction():
                            await self._db.table(self._table).insert(
                                {"key": key, "value": encoded, "expiration": exp}
                            )
                    except UniqueViolationError:
                        continue
                    return value
                await (
                    self._db.table(self._table)
                    .where("key", key)
                    .update({"value": encoded, "expiration": exp})
                )
                return value
        raise RuntimeError(f"Failed to increment cache key {key!r} after 16 contention retries.")

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically bump a window counter with one upsert (``ON CONFLICT .. RETURNING``)."""
        return await self._hint(bump_window(self._db, self._table, key, ttl, self._now()))

    async def forget(self, key: str) -> bool:
        deleted = await self._hint(self._db.table(self._table).where("key", key).delete())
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
        now = self._now()
        exp = now + max(0.0, float(ttl_seconds))
        await self._hint(
            self._db.table(self._locks_table)
            .where("key", name)
            .where("expiration", "<=", now)
            .delete()
        )
        try:
            async with self._db.transaction():
                await self._db.table(self._locks_table).insert(
                    {"key": name, "owner": owner, "expiration": exp}
                )
        except UniqueViolationError:
            return False
        return True

    async def release_lock(self, name: str, owner: str) -> bool:
        deleted = await self._hint(
            self._db.table(self._locks_table).where("key", name).where("owner", owner).delete()
        )
        return int(deleted) > 0

    async def force_release_lock(self, name: str) -> None:
        await self._hint(self._db.table(self._locks_table).where("key", name).delete())
