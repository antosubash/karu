"""Migration dataclass, status record, and transactional Migrator runner."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from karu._internal.errors import KaruError
from karu._internal.protocols import Clock
from karu.cache.store import LockTimeoutError
from karu.dates import now as date_now
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.schema.dump import load_schema_dump, parse_dump_migrations
from karu.schema.runner import Schema

__all__ = [
    "Migration",
    "MigrationLockError",
    "MigrationStatus",
    "MigrationUp",
    "Migrator",
]

type MigrationUp = Callable[[Schema], Awaitable[Any]]


class MigrationLockError(KaruError):
    """Raised when the migration concurrency lock cannot be acquired within lock_timeout."""


def _advisory_lock_key(table: str) -> int:
    digest = hashlib.sha256(f"karu:migrate:{table}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextlib.asynccontextmanager
async def _acquire_migration_lock(
    db: DB,
    table: str,
    lock: Any,
    *,
    lock_timeout: float,
    lock_ttl: float,
) -> AsyncGenerator[None]:
    if lock is not None:
        lock_name = f"karu:migrate:{table}"
        atomic_lock = (
            lock.lock(lock_name, seconds=lock_ttl)
            if callable(getattr(lock, "lock", None))
            else lock
        )
        try:
            await atomic_lock.block(lock_timeout)
        except LockTimeoutError as exc:
            raise MigrationLockError(
                f"Could not acquire migration lock {lock_name!r} within {lock_timeout}s."
            ) from exc
        try:
            yield
        finally:
            await atomic_lock.release()
        return

    if db.dialect.name == "postgresql":
        key = _advisory_lock_key(table)
        deadline = time.monotonic() + max(0.0, float(lock_timeout))
        async with db.primary_engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            while True:
                result = await conn.execute(
                    sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                )
                if bool(result.scalar()):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MigrationLockError(
                        f"Could not acquire Postgres advisory migration lock for {table!r} "
                        f"within {lock_timeout}s."
                    )
                await asyncio.sleep(min(0.05, remaining))
            try:
                yield
            finally:
                try:
                    await conn.execute(sa.text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                except BaseException:
                    with contextlib.suppress(Exception):
                        await conn.invalidate()
                    raise
        return

    yield


@dataclass(frozen=True, slots=True)
class Migration:
    """Immutable migration definition with async up(schema) callable."""

    name: str
    up: MigrationUp
    no_transaction: bool = False


@dataclass(frozen=True, slots=True)
class MigrationStatus:
    """Execution status entry returned by Migrator.status()."""

    name: str
    ran: bool
    batch: int | None = None
    ran_at: Any = None


class Migrator:
    """Applies ordered schema migrations with atomic DDL+tracking transactions."""

    def __init__(
        self,
        db: DB,
        migrations: Sequence[Migration],
        *,
        schema_dump: str | None = None,
        table: str = "migrations",
        clock: Clock | None = None,
    ) -> None:
        self.db = db
        self.schema = Schema(db)
        self.migrations: tuple[Migration, ...] = tuple(migrations)
        self.schema_dump = schema_dump
        self.table = validate_identifier(table)
        self._clock = clock

    def _now(self) -> Any:
        return self._clock.now() if self._clock is not None else date_now()

    async def ensure_table(self) -> None:
        if await self.schema.has_table(self.table):
            return
        await self.schema.create(
            self.table,
            lambda t: (
                t.string("name", 255).primary(),
                t.integer("batch"),
                t.timestamp_tz("ran_at"),
            ),
        )

    async def _applied_rows(self) -> dict[str, dict[str, Any]]:
        if not await self.schema.has_table(self.table):
            return {}
        rows = await self.db.table(self.table).use_writer().select("name", "batch", "ran_at").get()
        return {str(row["name"]): row for row in rows}

    async def _record(self, name: str, batch: int) -> None:
        tbl = sa.table(
            self.table,
            sa.column("name", type_=sa.String(255)),
            sa.column("batch", type_=sa.Integer()),
            sa.column("ran_at", type_=sa.DateTime(timezone=True)),
        )
        stmt = sa.insert(tbl).values(name=name, batch=batch, ran_at=self._now())
        await self.db._run_write(lambda c: c.execute(stmt), sql_hint=f"RECORD MIGRATION {name}")

    async def status(self) -> list[MigrationStatus]:
        applied = await self._applied_rows()
        out: list[MigrationStatus] = []
        for mig in self.migrations:
            row = applied.get(mig.name)
            if row is None:
                out.append(MigrationStatus(name=mig.name, ran=False))
            else:
                out.append(
                    MigrationStatus(
                        name=mig.name,
                        ran=True,
                        batch=int(row["batch"]),
                        ran_at=row["ran_at"],
                    )
                )
        return out

    async def missing(self) -> list[MigrationStatus]:
        """Migrations the database has run that are no longer registered."""
        registered = {migration.name for migration in self.migrations}
        return [
            MigrationStatus(name=name, ran=True, batch=int(row["batch"]), ran_at=row["ran_at"])
            for name, row in sorted((await self._applied_rows()).items())
            if name not in registered
        ]

    async def _run_unlocked(self) -> list[str]:
        existing_tables = set(await self.schema.tables())
        user_tables = existing_tables - {self.table}
        await self.ensure_table()
        applied = await self._applied_rows()
        if not applied and not user_tables and self.schema_dump:
            # In one transaction: tables without their records would run every migration again.
            async with self.db.transaction():
                await load_schema_dump(self.db, self.schema_dump)
                for name in parse_dump_migrations(self.schema_dump):
                    await self._record(name, 0)
            applied = await self._applied_rows()

        pending = [mig for mig in self.migrations if mig.name not in applied]
        if not pending:
            return []
        next_batch = max((int(r["batch"]) for r in applied.values()), default=0) + 1
        ran: list[str] = []
        for mig in pending:
            try:
                if mig.no_transaction:
                    await mig.up(self.schema)
                    await self._record(mig.name, next_batch)
                else:
                    async with self.schema.transaction():
                        await mig.up(self.schema)
                        await self._record(mig.name, next_batch)
            except Exception as exc:
                exc.add_note(f"While running migration {mig.name}.")
                raise
            ran.append(mig.name)
        return ran

    async def run(
        self,
        *,
        lock: Any = None,
        lock_timeout: float = 30.0,
        lock_ttl: float = 300.0,
    ) -> list[str]:
        async with _acquire_migration_lock(
            self.db,
            self.table,
            lock,
            lock_timeout=lock_timeout,
            lock_ttl=lock_ttl,
        ):
            return await self._run_unlocked()

    async def fresh(
        self,
        *,
        lock: Any = None,
        lock_timeout: float = 30.0,
        lock_ttl: float = 300.0,
    ) -> list[str]:
        async with _acquire_migration_lock(
            self.db,
            self.table,
            lock,
            lock_timeout=lock_timeout,
            lock_ttl=lock_ttl,
        ):
            await self.schema.drop_all_tables()
            return await self._run_unlocked()
