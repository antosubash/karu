"""Dialect-aware async Schema runner and introspection helpers."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Callable
from typing import Any

import sqlalchemy as sa

from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import DialectCapabilityError, ForeignKeyViolationError
from karu.schema._sqlite import (
    alter_sqlite_sync,
    sqlite_foreign_key_violations,
    sqlite_has_referencing_fks,
    sqlite_needs_rebuild,
)
from karu.schema._sqlite_sql import unique_constraints
from karu.schema.blueprint import Blueprint
from karu.schema.columns import IndexDef
from karu.schema.ops import (
    VERIFY_PG_INDEX_SQL,
    alter_postgres_sync,
    concurrent_index_name,
    create_index_concurrently_sync,
    create_table_sync,
    has_sync_alter_ops,
    operations,
    verify_pg_index_row,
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
        from karu.db.engine import open_connection

        conn = await open_connection(self.db.primary_engine, self.db.dialect.name, read_only=False)
        try:
            autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
            for idx in indexes:
                idx_name = concurrent_index_name(table, idx)
                await autocommit.run_sync(create_index_concurrently_sync, table, idx)
                row = (
                    (await autocommit.execute(sa.text(VERIFY_PG_INDEX_SQL), {"idx_name": idx_name}))
                    .mappings()
                    .first()
                )
                verify_pg_index_row(idx_name, table, idx.unique, row)
        finally:
            await conn.close()

    async def _run_ddl(self, fn: Callable[[Any], Any], sql_hint: str) -> None:
        """Run ``fn(sync_conn)`` as a write and forget the column types it may have changed.

        Until a transaction commits, other connections can still read the old ones, so forget
        them once more then.
        """
        tx = self.db.active_tx()
        if tx is not None:
            tx.after_commit(self.db.forget_column_types)
        try:
            await self.db._run_write(
                lambda c: c.run_sync(fn), sql_hint=sql_hint, undo_on_error=True
            )
        finally:
            self.db.forget_column_types()

    async def _alter_sqlite(self, bp: Blueprint) -> None:
        hint, tx = f"ALTER TABLE {bp.table}", self.db.active_tx()
        rebuilds = await self.db._run_read(
            lambda c: c.run_sync(sqlite_needs_rebuild, bp), sql_hint=hint, force_writer=True
        )
        # Another table's key may need a unique rule, which only this transaction checks.
        if tx is None and (rebuilds or bp.dropped_uniques):
            async with self.transaction():
                await self._run_ddl(lambda sc: alter_sqlite_sync(sc, bp), hint)
            return
        if tx is not None and rebuilds:
            declared = [*bp.foreign_keys, *(col.fk_ref for col in bp.columns if col.fk_ref)]
            fk_on = bool((await tx.conn.exec_driver_sql("PRAGMA foreign_keys")).scalar())
            if fk_on and (
                any(fk.ref_table == bp.table for fk in declared)
                or await tx.conn.run_sync(lambda sc: sqlite_has_referencing_fks(sc, bp.table))
            ):
                raise DialectCapabilityError(
                    f"Cannot safely rebuild SQLite table {bp.table!r} inside a transaction "
                    "while foreign keys are enabled and child tables reference it; open the "
                    "transaction with schema.transaction() instead of db.transaction()."
                )
        await self._run_ddl(lambda sc: alter_sqlite_sync(sc, bp), hint)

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

        await self._run_ddl(
            lambda sc: operations(sc).rename_table(old_id, new_id), f"RENAME {old_id}->{new_id}"
        )

    async def drop(self, table: str) -> None:
        tbl = validate_identifier(table)
        await self._run_ddl(lambda sc: operations(sc).drop_table(tbl), f"DROP TABLE {tbl}")

    async def drop_if_exists(self, table: str) -> None:
        tbl = validate_identifier(table)
        await self._run_ddl(
            lambda sc: operations(sc).drop_table(tbl, if_exists=True),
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

    async def unique_constraints(self, table: str) -> list[dict[str, Any]]:
        """List the unique constraints. ``indexes()`` lists the unique indexes."""
        tbl = validate_identifier(table)
        return await self._inspect(
            lambda i: unique_constraints(i.bind, tbl),
            f"LIST UNIQUE CONSTRAINTS {tbl}",
        )

    async def foreign_keys(self, table: str) -> list[dict[str, Any]]:
        tbl = validate_identifier(table)
        return await self._inspect(
            lambda i: [dict(fk) for fk in i.get_foreign_keys(tbl)], f"LIST FKS {tbl}"
        )

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Open a transaction in which every schema change is possible, as migrations do.

        SQLite can only rebuild a table that others reference while it doesn't enforce foreign
        keys, so they are checked before the commit instead.
        """
        if self.db.dialect.name != "sqlite" or self.db.in_transaction():
            async with self.db.transaction():
                yield
            return
        async with self.db.sqlite_transaction_without_foreign_keys() as tx:
            before = await tx.conn.run_sync(sqlite_foreign_key_violations)
            yield
            after = await tx.conn.run_sync(sqlite_foreign_key_violations)
            # Only counted, as a rebuild or a rename changes how an old violation is reported.
            if len(after) > len(before):
                raise ForeignKeyViolationError(
                    f"Foreign key check failed: {', '.join(sorted(set(after)))}"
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
        # SQLite ignores this pragma inside a transaction, so it is set around one.
        async with self.db.sqlite_transaction_without_foreign_keys():
            yield

    async def ensure_vector_extension(self) -> None:
        if not self.db.dialect.supports_vector:
            raise DialectCapabilityError(
                f"pgvector extension is not supported on {self.db.dialect.name}."
            )
        await self.db._run_write(
            lambda c: c.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector"),
            sql_hint="CREATE EXTENSION vector",
        )
