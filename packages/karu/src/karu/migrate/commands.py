"""Built-in console commands for database migrations and schema dumps."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.db.errors import DBError
from karu.migrate._checks import find_problems
from karu.migrate.migration import MigrationStatus
from karu.scaffold._make_migration import MakeMigrationCommand
from karu.schema.dump import dump_schema

__all__ = [
    "MakeMigrationCommand",
    "MigrateCheckCommand",
    "MigrateCommand",
    "MigrateFreshCommand",
    "MigrateStatusCommand",
    "SchemaDumpCommand",
]


def _migration_lock(app: Any) -> Any:
    """Select the migration concurrency lock backend for console migration commands.

    On PostgreSQL, return ``None`` so ``Migrator`` uses Postgres session advisory locks
    (cluster-wide and independent of application tables). When ``CACHE_DRIVER=database``,
    return ``None`` because ``cache_locks`` may not exist yet or gets dropped by
    ``migrate:fresh``.
    """
    if app.db.dialect.name == "postgresql" or app.config.cache.driver == "database":
        return None
    return app.cache


async def _warn_about_problems(c: ConsoleContext) -> None:
    try:
        problems = await find_problems(c.app.db)
    except DBError as exc:  # the migrations are done, so this must not look like their failure
        problems = [f"Could not check the tables: {exc}"]
    for problem in problems:
        c.warning(problem)


class MigrateCommand:
    """Run all pending database migrations."""

    name = "migrate"
    with_startup_hooks = False
    description = "Run pending database migrations."

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        ran = await c.app.migrator().run(lock=_migration_lock(c.app))
        if not ran:
            c.info("Nothing to migrate.")
        for name in ran:
            c.info(f"Migrated: {name}")
        await _warn_about_problems(c)
        return 0


class MigrateCheckCommand:
    """Look for tables that an earlier version of Karu made wrongly."""

    name = "migrate:check"
    with_startup_hooks = False
    description = (
        "Find tables that need a repair migration. It doesn't compare the models with the tables."
    )

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        problems = await find_problems(c.app.db)
        for problem in problems:
            c.warning(problem)
        if not problems:
            c.info("No problems found.")
        return 1 if problems else 0


class MigrateFreshCommand:
    """Drop all tables and re-run all registered migrations."""

    name = "migrate:fresh"
    with_startup_hooks = False
    description = "Drop all tables and re-run all migrations."

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        if not c.confirm_to_proceed("Drop all tables and re-run all migrations?"):
            return 1
        ran = await c.app.migrator().fresh(lock=_migration_lock(c.app))
        if not ran:
            c.info("Database refreshed (no migrations registered).")
        for name in ran:
            c.info(f"Migrated: {name}")
        await _warn_about_problems(c)
        return 0


class MigrateStatusCommand:
    """Display status of all registered database migrations."""

    name = "migrate:status"
    with_startup_hooks = False
    description = "Show the status of each migration."
    params = (click.Option(["--json"], is_flag=True, help="Print JSON."),)

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        migrator = c.app.migrator()
        statuses = await migrator.status()
        missing = await migrator.missing()
        gone = {item.name for item in missing}
        statuses = [*statuses, *missing]

        def state(item: MigrationStatus) -> str:
            if item.name in gone:
                return "Missing"
            return "Ran" if item.ran else "Pending"

        if c.params["json"]:
            records = [
                {
                    "migration": item.name,
                    "status": state(item),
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
                state(item),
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
        if missing:
            c.warning("Missing migrations ran on this database but are not registered any more.")
        return 0


def _default_dump_path(root: Path) -> Path:
    app_database = root / "app" / "database"
    if app_database.is_dir():
        return app_database / "schema" / "schema.sql"
    return root / "database" / "schema.sql"


class SchemaDumpCommand:
    """Dump the active database schema DDL to stdout or a SQL file."""

    name = "schema:dump"
    with_startup_hooks = False
    description = "Dump database schema DDL to a file."
    params = (
        click.Option(["--stdout"], is_flag=True, help="Print the schema."),
        ValueOption(
            ["--output"],
            type=click.Path(dir_okay=False, path_type=Path),
            help="File to write, instead of the app's schema.sql.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        sql = await dump_schema(c.app.db)
        if c.params["stdout"]:
            c.echo_raw(sql)
            return 0
        out_path = c.params["output"] or _default_dump_path(resolve_app_root(c.app))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(sql, encoding="utf-8")
        c.info(f"Schema dumped to {out_path}")
        return 0
