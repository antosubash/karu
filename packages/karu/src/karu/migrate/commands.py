"""Built-in console commands for database migrations and schema dumps."""

from __future__ import annotations

import re
from pathlib import Path

from karu._internal.json import encode_json_str
from karu.console.command import ConsoleContext
from karu.date import now as date_now
from karu.schema.dump import dump_schema


def _flag_value(args: tuple[str, ...], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, arg in enumerate(args):
        if arg == flag and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


__all__ = [
    "MakeMigrationCommand",
    "MigrateCommand",
    "MigrateFreshCommand",
    "MigrateStatusCommand",
    "SchemaDumpCommand",
]

_MIGRATION_NAME_RE = re.compile(r"^[a-zA-Z0-9_]+$")

_MIGRATION_TEMPLATE = """\"\"\"Migration: {name}.\"\"\"

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    \"\"\"Apply the {name} schema change.\"\"\"
    _ = schema


MIGRATION = Migration(name="{full_name}", up=up)
"""


def _app_root(c: ConsoleContext) -> Path:
    root = getattr(getattr(c.app, "env", None), "root", None)
    return Path(root) if root is not None else Path.cwd()


def _to_snake(raw: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    return re.sub(r"_+", "_", s1).lower().strip("_")


class MigrateCommand:
    """Run all pending database migrations."""

    name = "migrate"
    description = "Run pending database migrations."
    usage = "migrate"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate requires an application instance.")
            return 1
        ran = await c.app.migrator().run()
        if not ran:
            c.info("Nothing to migrate.")
            return 0
        for name in ran:
            c.info(f"Migrated: {name}")
        return 0


class MigrateFreshCommand:
    """Drop all tables and re-run all registered migrations."""

    name = "migrate:fresh"
    description = "Drop all tables and re-run all migrations."
    usage = "migrate:fresh [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate:fresh requires an application instance.")
            return 1
        if "--force" in c.args:
            c.force = True
        if not c.confirm_to_proceed("Drop all tables and re-run all migrations?"):
            return 1
        ran = await c.app.migrator().fresh()
        if not ran:
            c.info("Database refreshed (no migrations registered).")
            return 0
        for name in ran:
            c.info(f"Migrated: {name}")
        return 0


class MigrateStatusCommand:
    """Display status of all registered database migrations."""

    name = "migrate:status"
    description = "Show the status of each migration."
    usage = "migrate:status [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("migrate:status requires an application instance.")
            return 1
        statuses = await c.app.migrator().status()
        if c.options.get("json") or "--json" in c.args:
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


class MakeMigrationCommand:
    """Generate a new timestamped migration module file."""

    name = "make:migration"
    description = "Create a new timestamped migration file."
    usage = "make:migration <name> [--dir=<path>]"

    async def handle(self, c: ConsoleContext) -> int:
        positional = [a for a in c.args if not a.startswith("-")]
        if not positional:
            c.error("Usage: make:migration <name> [--dir=<path>]")
            return 1
        raw_name = positional[0]
        if not _MIGRATION_NAME_RE.match(raw_name):
            c.error(f"Invalid migration name {raw_name!r}; use letters, digits, and underscores.")
            return 1
        snake = _to_snake(raw_name)
        if not snake:
            c.error(f"Invalid migration name {raw_name!r}.")
            return 1
        dir_arg = _flag_value(c.args, "--dir")
        target_dir = Path(dir_arg) if dir_arg else _app_root(c) / "app" / "migrations"
        target_dir.mkdir(parents=True, exist_ok=True)
        clock = getattr(c.app, "clock", None)
        ts = (clock.now() if clock is not None else date_now()).strftime("%Y%m%d%H%M%S")
        full_name = f"m{ts}_{snake}"
        path = target_dir / f"{full_name}.py"
        path.write_text(
            _MIGRATION_TEMPLATE.format(name=snake, full_name=full_name),
            encoding="utf-8",
        )
        c.info(f"Created migration: {path}")
        c.info("Register it by importing MIGRATION and adding it to Options(migrations=(...)).")
        return 0


class SchemaDumpCommand:
    """Dump the active database schema DDL to stdout or a SQL file."""

    name = "schema:dump"
    description = "Dump database schema DDL to a file."
    usage = "schema:dump [--stdout] [--output=<path>]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("schema:dump requires an application instance.")
            return 1
        sql = await dump_schema(c.app.db)
        if "--stdout" in c.args:
            c.echo_raw(sql)
            return 0
        out_arg = _flag_value(c.args, "--output")
        out_path = Path(out_arg) if out_arg else _app_root(c) / "database" / "schema.sql"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(sql, encoding="utf-8")
        c.info(f"Schema dumped to {out_path}")
        return 0
