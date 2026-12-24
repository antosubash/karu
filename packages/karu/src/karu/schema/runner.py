"""Dialect-aware async Schema runner and introspection helpers."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Callable
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import DialectCapabilityError
from karu.db.tx import bind_pinned_conn, get_pinned_conn, mark_sticky, reset_pinned_conn
from karu.schema.blueprint import Blueprint
from karu.schema.columns import IndexDef
from karu.schema.ops import (
    VERIFY_PG_INDEX_SQL,
    alter_postgres_sync,
    alter_sqlite_sync,
    concurrent_index_name,
    concurrent_index_sql,
    create_table_sync,
    has_sync_alter_ops,
    sqlite_has_referencing_fks,
    sqlite_needs_rebuild,
    verify_pg_index_row,
    verify_sqlite_foreign_keys,
)

__all__ = ["Schema"]


class Schema:
    """Async DDL and schema introspection runner bound to a DB instance."""

    def __init__(self, db: DB) -> None:
        self.db = db

    def _validate_online_indexes(self, indexes: list[IndexDef]) -> list[IndexDef]:
        online = [idx for idx in indexes if idx.online]
        if not online:
            return []
        if not self.db.dialect.supports_concurrent_index:
            raise DialectCapabilityError(
                f"Concurrent (online=True) indexes are not supported on {self.db.dialect.name}."
            )
        if self.db.in_transaction():
            raise DialectCapabilityError(
                "online=True concurrent indexes require NoTransaction (outside any transaction)."
            )
        return online

    async def _run_concurrent_indexes(self, table: str, indexes: list[IndexDef]) -> None:
        async with self.db.primary_engine.connect() as conn:
            autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
            for idx in indexes:
                idx_name = concurrent_index_name(table, idx)
                await autocommit.exec_driver_sql(concurrent_index_sql(table, idx))
                row = (
                    (await autocommit.execute(sa.text(VERIFY_PG_INDEX_SQL), {"idx_name": idx_name}))
                    .mappings()
                    .first()
                )
                verify_pg_index_row(idx_name, table, idx.unique, row)

    async def _run_ddl(self, fn: Callable[[Any], Any], sql_hint: str) -> None:
        """Run ``fn(sync_conn)`` as a write and forget the column types it may have changed."""
        try:
            await self.db._run_write(lambda c: c.run_sync(fn), sql_hint=sql_hint)
        finally:
            self.db.forget_column_types()

    async def _alter_sqlite(self, bp: Blueprint) -> None:
        if self.db.sticky:
            mark_sticky(self.db.identity)
        tx = self.db.active_tx()
        if tx is not None and sqlite_needs_rebuild(bp):
            fk_on = bool((await tx.conn.exec_driver_sql("PRAGMA foreign_keys")).scalar())
            if fk_on and await tx.conn.run_sync(
                lambda sc: sqlite_has_referencing_fks(sc, bp.table)
            ):
                raise DialectCapabilityError(
                    f"Cannot safely rebuild SQLite table {bp.table!r} inside a transaction "
                    "while foreign keys are enabled and child tables reference it; use "
                    "no_transaction=True or run alter() outside a transaction."
                )
        if tx is not None or get_pinned_conn(self.db.identity) is not None:
            await self._run_ddl(
                lambda sc: alter_sqlite_sync(sc, bp, defer_fk=tx is not None),
                f"ALTER TABLE {bp.table}",
            )
            return
        async with self.db.primary_engine.connect() as conn:
            ac = await conn.execution_options(isolation_level="AUTOCOMMIT")
            fk_was_on = bool((await ac.exec_driver_sql("PRAGMA foreign_keys")).scalar())
            if fk_was_on:
                await ac.exec_driver_sql("PRAGMA foreign_keys = OFF")
            try:
                await ac.exec_driver_sql("BEGIN")
                try:
                    await ac.run_sync(lambda sc: alter_sqlite_sync(sc, bp, defer_fk=False))
                    await ac.run_sync(lambda sc: verify_sqlite_foreign_keys(sc, bp.table))
                except BaseException:
                    await ac.exec_driver_sql("ROLLBACK")
                    raise
                await ac.exec_driver_sql("COMMIT")
            finally:
                self.db.forget_column_types()
                if fk_was_on:
                    await ac.exec_driver_sql("PRAGMA foreign_keys = ON")

    async def create(self, table: str, fn: Callable[[Blueprint], Any]) -> None:
        bp = Blueprint(table)
        fn(bp)
        online = self._validate_online_indexes(bp.indexes)
        dialect = self.db.dialect.name
        await self._run_ddl(
            lambda sc: create_table_sync(sc, bp, dialect), f"CREATE TABLE {bp.table}"
        )
        if online:
            await self._run_concurrent_indexes(bp.table, online)

    async def alter(self, table: str, fn: Callable[[Blueprint], Any]) -> None:
        bp = Blueprint(table)
        fn(bp)
        online = self._validate_online_indexes(bp.indexes)
        if has_sync_alter_ops(bp):
            if self.db.dialect.name == "sqlite":
                await self._alter_sqlite(bp)
            else:
                await self._run_ddl(
                    lambda sc: alter_postgres_sync(sc, bp), f"ALTER TABLE {bp.table}"
                )
        if online:
            await self._run_concurrent_indexes(bp.table, online)

    async def rename(self, old: str, new: str) -> None:
        old_id, new_id = validate_identifier(old), validate_identifier(new)

        def _sync(sc: Any) -> None:
            Operations(MigrationContext.configure(sc)).rename_table(old_id, new_id)

        await self._run_ddl(_sync, f"RENAME {old_id}->{new_id}")

    async def drop(self, table: str) -> None:
        tbl = validate_identifier(table)

        def _sync(sc: Any) -> None:
            Operations(MigrationContext.configure(sc)).drop_table(tbl)

        await self._run_ddl(_sync, f"DROP TABLE {tbl}")

    async def drop_if_exists(self, table: str) -> None:
        tbl = validate_identifier(table)
        await self._run_ddl(
            lambda sc: sc.exec_driver_sql(f'DROP TABLE IF EXISTS "{tbl}"'),
            f"DROP TABLE IF EXISTS {tbl}",
        )

    async def drop_all_tables(self) -> None:
        names = await self.tables()
        if not names:
            return
        if self.db.dialect.name == "postgresql":
            quoted = ", ".join(f'"{validate_identifier(n)}"' for n in names)
            await self._run_ddl(
                lambda sc: sc.exec_driver_sql(f"DROP TABLE IF EXISTS {quoted} CASCADE"),
                "DROP ALL TABLES",
            )
            return

        def _drop_sqlite_sync(sc: Any) -> None:
            sc.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
            inspector = sa.inspect(sc)
            for view in inspector.get_view_names():
                sc.exec_driver_sql(f'DROP VIEW "{validate_identifier(view)}"')
            parents_first = [n for n, _ in inspector.get_sorted_table_and_fkc_names() if n]
            for name in reversed(parents_first):
                sc.exec_driver_sql(f'DROP TABLE IF EXISTS "{validate_identifier(name)}"')

        await self._run_ddl(_drop_sqlite_sync, "DROP ALL TABLES")

    async def _inspect[T](self, fn: Callable[[sa.Inspector], T], sql_hint: str) -> T:
        return await self.db._run_read(
            lambda c: c.run_sync(lambda sc: fn(sa.inspect(sc))),
            sql_hint=sql_hint,
            force_writer=True,
            retry_safe=True,
        )

    async def has_table(self, table: str) -> bool:
        tbl = validate_identifier(table)
        return await self._inspect(lambda i: bool(i.has_table(tbl)), f"HAS TABLE {tbl}")

    async def has_column(self, table: str, column: str) -> bool:
        return any(col["name"] == column for col in await self.columns(table))

    async def tables(self) -> list[str]:
        return await self._inspect(lambda i: sorted(i.get_table_names()), "LIST TABLES")

    async def columns(self, table: str) -> list[dict[str, Any]]:
        tbl = validate_identifier(table)
        return await self._inspect(
            lambda i: [dict(col) for col in i.get_columns(tbl)], f"LIST COLUMNS {tbl}"
        )

    async def indexes(self, table: str) -> list[dict[str, Any]]:
        tbl = validate_identifier(table)
        return await self._inspect(
            lambda i: [dict(idx) for idx in i.get_indexes(tbl)], f"LIST INDEXES {tbl}"
        )

    async def foreign_keys(self, table: str) -> list[dict[str, Any]]:
        tbl = validate_identifier(table)
        return await self._inspect(
            lambda i: [dict(fk) for fk in i.get_foreign_keys(tbl)], f"LIST FKS {tbl}"
        )

    @contextlib.asynccontextmanager
    async def without_foreign_key_constraints(self) -> AsyncGenerator[None]:
        if self.db.dialect.name == "postgresql":
            async with self.db.transaction() as tx:
                await tx.conn.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
                yield
                await tx.conn.exec_driver_sql("SET LOCAL session_replication_role = 'origin'")
            return
        tx = self.db.active_tx()
        if tx is not None:
            await tx.conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
            yield
            return
        async with self.db.primary_engine.connect() as conn:
            # Sent to the driver: SQLite ignores this pragma inside a transaction, which any
            # statement on ``conn`` would begin.
            driver: Any = (await conn.get_raw_connection()).driver_connection
            await driver.execute("PRAGMA foreign_keys = OFF")
            token = bind_pinned_conn(self.db.identity, conn)
            try:
                yield
            finally:
                reset_pinned_conn(token)
                await driver.execute("PRAGMA foreign_keys = ON")

    async def ensure_vector_extension(self) -> None:
        if not self.db.dialect.supports_vector:
            raise DialectCapabilityError(
                f"pgvector extension is not supported on {self.db.dialect.name}."
            )
        await self.db._run_write(
            lambda c: c.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector"),
            sql_hint="CREATE EXTENSION vector",
        )
