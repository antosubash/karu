"""Built-in console commands for database migrations and schema dumps."""

from __future__ import annotations

from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu.console._args import flag_value, has_flag
from karu.console.command import ConsoleContext
from karu.scaffold._make_migration import MakeMigrationCommand
from karu.schema.dump import dump_schema

__all__ = [
    "MakeMigrationCommand",
    "MigrateCommand",
    "MigrateFreshCommand",
    "MigrateStatusCommand",
    "SchemaDumpCommand",
]


class MigrateCommand:
    """Run all pending database migrations."""

    name = "migrate"
    with_startup_hooks = False
    description = "Run pending database migrations."
    usage = "migrate"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate requires an application instance.")
            return 1
        lock = (
            None
            if c.app.db.dialect.name == "postgres" and c.app.config.cache.driver == "memory"
            else c.app.cache
        )
        ran = await c.app.migrator().run(lock=lock)
        if not ran:
            c.info("Nothing to migrate.")
            return 0
        for name in ran:
            c.info(f"Migrated: {name}")
        return 0


class MigrateFreshCommand:
    """Drop all tables and re-run all registered migrations."""

    name = "migrate:fresh"
    with_startup_hooks = False
    description = "Drop all tables and re-run all migrations."
    usage = "migrate:fresh [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate:fresh requires an application instance.")
            return 1
        if has_flag(c.args, "--force"):
            c.force = True
        if not c.confirm_to_proceed("Drop all tables and re-run all migrations?"):
            return 1
        lock = (
            None
            if c.app.db.dialect.name == "postgres" and c.app.config.cache.driver == "memory"
            else c.app.cache
        )
        ran = await c.app.migrator().fresh(lock=lock)
        if not ran:
            c.info("Database refreshed (no migrations registered).")
            return 0
        for name in ran:
            c.info(f"Migrated: {name}")
        return 0


class MigrateStatusCommand:
    """Display status of all registered database migrations."""

    name = "migrate:status"
    with_startup_hooks = False
    description = "Show the status of each migration."
    usage = "migrate:status [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate:status requires an application instance.")
            return 1
        statuses = await c.app.migrator().status()
        if c.options.get("json") or has_flag(c.args, "--json"):
            records = [
                {
                    "migration": item.name,
                    "status": "Ran" if item.ran else "Pending",
                    "ran": bool(item.ran),
                    "batch": item.batch,
                    "ran_at": str(item.ran_at) if item.ran_at is not None else None,
                }
                for item in statuses
            ]
            c.echo_raw(encode_json_str(records))
            return 0
        rows = [
            (
                item.name,
                "Ran" if item.ran else "Pending",
                str(item.batch) if item.batch is not None else "-",
                str(item.ran_at) if item.ran_at is not None else "-",
            )
            for item in statuses
        ]
        c.table(
            ("Migration", "Status", "Batch", "Ran At"),
            rows,
            title="Migration Status",
            no_wrap_columns=("Status", "Batch"),
        )
        return 0


class SchemaDumpCommand:
    """Dump the active database schema DDL to stdout or a SQL file."""

    name = "schema:dump"
    with_startup_hooks = False
    description = "Dump database schema DDL to a file."
    usage = "schema:dump [--stdout] [--output=<path>]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("schema:dump requires an application instance.")
            return 1
        sql = await dump_schema(c.app.db)
        if has_flag(c.args, "--stdout"):
            c.echo_raw(sql)
            return 0
        out_arg = flag_value(c.args, "--output")
        out_path = Path(out_arg) if out_arg else resolve_app_root(c.app) / "database" / "schema.sql"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(sql, encoding="utf-8")
        c.info(f"Schema dumped to {out_path}")
        return 0
