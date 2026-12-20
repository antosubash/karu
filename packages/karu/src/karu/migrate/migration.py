"""Migration dataclass, status record, and transactional Migrator runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from karu._internal.protocols import Clock
from karu.date import now as date_now
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.schema.dump import load_schema_dump, parse_dump_migrations
from karu.schema.runner import Schema

__all__ = ["Migration", "MigrationStatus", "MigrationUp", "Migrator"]

type MigrationUp = Callable[[Schema], Awaitable[Any]]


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

    async def run(self) -> list[str]:
        existing_tables = set(await self.schema.tables())
        user_tables = existing_tables - {self.table}
        await self.ensure_table()
        applied = await self._applied_rows()
        if not applied and not user_tables and self.schema_dump:
            await load_schema_dump(self.db, self.schema_dump)
            baseline = parse_dump_migrations(self.schema_dump)
            if baseline:
                async with self.db.transaction():
                    for name in baseline:
                        await self._record(name, 0)
                applied = await self._applied_rows()

        pending = [mig for mig in self.migrations if mig.name not in applied]
        if not pending:
            return []
        next_batch = max((int(r["batch"]) for r in applied.values()), default=0) + 1
        ran: list[str] = []
        for mig in pending:
            if mig.no_transaction:
                await mig.up(self.schema)
                await self._record(mig.name, next_batch)
            else:
                async with self.db.transaction():
                    await mig.up(self.schema)
                    await self._record(mig.name, next_batch)
            ran.append(mig.name)
        return ran

    async def fresh(self) -> list[str]:
        await self.schema.drop_all_tables()
        return await self.run()
