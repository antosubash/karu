"""``make:migration``: unique ordered timestamps, inferred stubs and auto-registration."""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import click

from karu._internal.fs import resolve_app_root
from karu.console.command import ConsoleContext
from karu.dates import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._common import MIGRATIONS_INIT
from karu.scaffold._fields import (
    TABLE_NAMES,
    Field,
    Target,
    find_target,
    guess_fields,
    import_lines,
    model_folders,
    parse_fields,
)
from karu.scaffold._make_base import (
    database_dir,
    display_path,
    ensure_package,
    make_params,
    package_of,
    snake_case,
)
from karu.scaffold._registry import append_entry

__all__ = [
    "MakeMigrationCommand",
    "add_table_migration",
    "create_migration_file",
    "register_migration",
]

_MIGRATION_NAME_RE = re.compile(r"^[a-zA-Z0-9_]+$")
_CREATE_RE = re.compile(r"^create_(\w+?)(?:_table)?$")
_ALTER_RE = re.compile(r"^add_(\w+?)_to_(\w+?)(?:_table)?$")

# Karu's own tables: what make:migration writes when it is named after one, without fields.
# The name is the function that makes the table: (module, the ready-made migration).
_OWN_TABLES = {
    "create_cache_tables": ("karu.cache", "cache_migration"),
    "create_conversation_tables": ("karu.ai", "conversations_migration"),
    "create_features_table": ("karu.feature", "features_migration"),
    "create_notifications_table": ("karu.notification", "notifications_migration"),
    "create_pgvector_documents_table": ("karu.search", "pgvector_documents_migration"),
    "create_push_subscriptions_table": ("karu.notification", "push_subscriptions_migration"),
    "create_queue_tables": ("karu.queue", "queue_migration"),
    "create_search_documents_table": ("karu.search", "search_documents_migration"),
    "create_sessions_table": ("karu.session", None),
    "create_workflow_tables": ("karu.workflow", "workflows_migration"),
}


def _render(snake: str, full_name: str, fields: Sequence[Field], columns: str) -> str:
    created = _CREATE_RE.match(snake)
    if created:
        return _stubs.MIGRATION_CREATE.format(
            snake=snake,
            full_name=full_name,
            table=created.group(1),
            columns=columns + "".join(field.migration() for field in fields),
        )
    altered = _ALTER_RE.match(snake)
    if altered:
        fields = fields or guess_fields(altered.group(1).split("_and_"))
        # Rows that are already there have no value for a new column.
        added = [replace(field, nullable=True) for field in fields]
        return _stubs.MIGRATION_ALTER.format(
            snake=snake,
            full_name=full_name,
            columns="".join(field.migration() for field in added),
            table=altered.group(2),
        )
    return _stubs.MIGRATION_BLANK.format(snake=snake, full_name=full_name)


def _unique_stamp(directory: Path, start: datetime) -> str:
    """The first ``YYYYmmddHHMMSS`` at/after ``start`` that is later than every existing
    migration, so files generated in the same second still sort in creation order."""
    existing = sorted(
        p.name[1:15] for p in directory.glob("m[0-9]*_*.py") if p.name[1:15].isdigit()
    )
    stamp = start.strftime("%Y%m%d%H%M%S")
    if existing and stamp <= existing[-1]:
        latest = datetime.strptime(existing[-1], "%Y%m%d%H%M%S")
        stamp = (latest + timedelta(seconds=1)).strftime("%Y%m%d%H%M%S")
    return stamp


def create_migration_file(
    directory: Path,
    snake: str,
    *,
    now: datetime,
    fields: Sequence[Field] = (),
    source: str | None = None,
    columns: str = "",
) -> tuple[Path, str]:
    """Write a new migration module and return ``(path, full_name)``.

    Raises ``FileExistsError`` when a migration with the same name already exists.
    """
    directory.mkdir(parents=True, exist_ok=True)
    clash = next(iter(sorted(directory.glob(f"m[0-9]*_{snake}.py"))), None)
    if clash is not None:
        raise FileExistsError(f"A migration named {snake!r} already exists: {clash.name}")
    full_name = f"m{_unique_stamp(directory, now)}_{snake}"
    path = directory / f"{full_name}.py"
    text = (
        _render(snake, full_name, fields, columns)
        if source is None
        else source.format(name=full_name)
    )
    path.write_text(text, encoding="utf-8")
    return path, full_name


def register_migration(
    directory: Path, full_name: str, snake: str, *, root: Path | None = None
) -> bool:
    """Append ``full_name`` to ``MIGRATIONS`` in ``directory/__init__.py`` (created if absent).

    Returns ``False`` when the registry does not have the generated shape (edit it by hand).
    """
    init = directory / "__init__.py"
    if directory.parent.name == "database":
        ensure_package(directory.parent)
    if not init.exists():
        init.write_text(MIGRATIONS_INIT, encoding="utf-8")
    text = init.read_text(encoding="utf-8")
    package = package_of(directory, root)
    alias = snake.upper()
    if re.search(rf"\b{alias}\b", text):  # imported, defined or listed under that name
        alias = f"{alias}_{full_name[1:15]}"
    updated = append_entry(
        text,
        "MIGRATIONS",
        package=package,
        module=f"{package}.{full_name}",
        name="MIGRATION",
        alias=alias,
    )
    if updated is None:
        return False
    init.write_text(updated, encoding="utf-8")
    return True


class MakeMigrationCommand:
    """Generate a new timestamped migration module and register it in ``MIGRATIONS``."""

    name = "make:migration"
    with_startup_hooks = False
    description = "Create a new timestamped migration file (create_<table> / add_<col>_to_<t>)."
    params = make_params(click.Argument(["fields"], nargs=-1))

    async def handle(self, c: ConsoleContext) -> int:
        raw_name: str = c.params["name"]
        snake = snake_case(raw_name) if _MIGRATION_NAME_RE.match(raw_name) else ""
        if not snake:
            c.error(f"Invalid migration name {raw_name!r}; use letters, digits, and underscores.")
            return 1
        if c.params["fields"] and not (_ALTER_RE.match(snake) or _CREATE_RE.match(snake)):
            c.error("Fields need a name like create_posts or add_slug_to_posts.")
            return 1
        try:
            folders = model_folders(resolve_app_root(c.app))

            def find(model: str) -> Target:
                return find_target(model, folders)[0]

            taken = TABLE_NAMES if _CREATE_RE.match(snake) else ()
            fields = parse_fields(c.params["fields"], find, taken=taken)
            altered = _ALTER_RE.match(snake)
            if altered and not fields:
                fields = guess_fields(altered.group(1).split("_and_"), find)
        except ValueError as exc:
            c.error(str(exc))
            return 1
        app_dir = resolve_app_root(c.app) / "app"
        directory = c.params["directory"] or database_dir(app_dir, "migrations")
        source = None
        if snake in _OWN_TABLES and not fields:
            module, ready_made = _OWN_TABLES[snake]
            if _app_uses(app_dir, snake, ready_made):
                c.error(f"The app makes these tables already: its code uses {snake}().")
                return 1
            source = _tables_source(module, snake)
            c.info(f"This makes Karu's own tables. For a table of yours, give fields to {snake}.")
        return generate_migration(c, directory, snake, _now(c), fields=fields, source=source)


def _app_uses(app_dir: Path, function: str, ready_made: str | None) -> bool:
    names = {name for name in (function, ready_made) if name}
    return any(_uses(path, names) for path in app_dir.rglob("*.py"))


def _tables_source(module: str, function: str) -> str:
    title = function.replace("_", " ").capitalize()
    imports = import_lines(
        [
            "from karu.migrate import Migration",
            "from karu.schema import Schema",
            f"from {module} import {function}",
        ]
    )
    return _stubs.MIGRATION_TABLES.format(title=title, imports=imports, function=function)


def add_table_migration(c: ConsoleContext, module: str, function: str, ready_made: str) -> None:
    """Add the migration ``function`` of ``module``, unless the app has its tables already.

    A generated class needs those tables. An app has them when its code calls ``function``, or
    Karu's ``ready_made`` migration.
    """
    app_dir = resolve_app_root(c.app) / "app"
    if _app_uses(app_dir, function, ready_made):
        return
    source = _tables_source(module, function)
    directory = database_dir(app_dir, "migrations")
    generate_migration(c, directory, function, _now(c), source=source)


def _uses(path: Path, names: set[str]) -> bool:
    """Whether the code at ``path`` names one of ``names``. A comment or docstring doesn't count."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    return any(
        (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.Attribute) and node.attr in names)
        or (isinstance(node, ast.alias) and node.name in names)
        for node in ast.walk(tree)
    )


def _now(c: ConsoleContext) -> datetime:
    clock = getattr(c.app, "clock", None)
    return clock.now() if clock is not None else date_now()


def generate_migration(
    c: ConsoleContext,
    directory: Path,
    snake: str,
    now: datetime,
    *,
    fields: Sequence[Field] = (),
    source: str | None = None,
    columns: str = "",
) -> int:
    """Create + register a migration, reporting on ``c``; returns the exit code."""
    try:
        path, full_name = create_migration_file(
            directory, snake, now=now, fields=fields, source=source, columns=columns
        )
    except (FileExistsError, ValueError) as exc:
        c.error(str(exc))
        return 1
    c.info(f"Created migration {display_path(path, c)}")
    if register_migration(directory, full_name, snake, root=resolve_app_root(c.app)):
        init = display_path(directory / "__init__.py", c)
        c.info(f"Registered it in {init}; make sure Options(migrations=MIGRATIONS) uses it.")
    else:
        c.warning(
            "Could not find a MIGRATIONS tuple to update: import MIGRATION from the new "
            "module and add it to Options(migrations=(...))."
        )
    return 0
