"""``make:migration``: unique ordered timestamps, inferred stubs and auto-registration."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu.console._args import positional_args
from karu.console.command import ConsoleContext
from karu.date import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._common import MIGRATIONS_INIT
from karu.scaffold._make_base import display_path, snake_case, target_dir

__all__ = ["MakeMigrationCommand", "create_migration_file", "register_migration"]

_MIGRATION_NAME_RE = re.compile(r"^[a-zA-Z0-9_]+$")
_CREATE_RE = re.compile(r"^create_(\w+?)(?:_table)?$")
_ALTER_RE = re.compile(r"^add_(\w+?)_to_(\w+?)(?:_table)?$")
_TUPLE_RE = re.compile(r"^(MIGRATIONS\b[^=\n]*=\s*\()(.*?)(\))", re.MULTILINE | re.DOTALL)
_USAGE = "make:migration <name> [--dir=<path>]"


def _render(snake: str, full_name: str) -> str:
    created = _CREATE_RE.match(snake)
    if created:
        return _stubs.MIGRATION_CREATE.format(
            snake=snake, full_name=full_name, table=created.group(1), columns=""
        )
    altered = _ALTER_RE.match(snake)
    if altered:
        return _stubs.MIGRATION_ALTER.format(
            snake=snake, full_name=full_name, column=altered.group(1), table=altered.group(2)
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
    directory: Path, snake: str, *, now: datetime, columns: str = ""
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
    created = _CREATE_RE.match(snake)
    if created and columns:
        source = _stubs.MIGRATION_CREATE.format(
            snake=snake, full_name=full_name, table=created.group(1), columns=columns
        )
    else:
        source = _render(snake, full_name)
    path.write_text(source, encoding="utf-8")
    return path, full_name


def _package_of(directory: Path, root: Path | None) -> str:
    resolved = directory.resolve()
    if root is not None and resolved.is_relative_to(root.resolve()):
        return ".".join(resolved.relative_to(root.resolve()).parts)
    return ".".join(resolved.parts[-2:])


def register_migration(
    directory: Path, full_name: str, snake: str, *, root: Path | None = None
) -> bool:
    """Append ``full_name`` to ``MIGRATIONS`` in ``directory/__init__.py`` (created if absent).

    Returns ``False`` when the registry does not have the generated shape (edit it by hand).
    """
    init = directory / "__init__.py"
    if not init.exists():
        init.write_text(MIGRATIONS_INIT, encoding="utf-8")
    text = init.read_text(encoding="utf-8")
    match = _TUPLE_RE.search(text)
    if match is None:
        return False
    alias = snake.upper()
    items = [i.strip() for i in match.group(2).replace("\n", " ").split(",") if i.strip()]
    if alias in items:
        alias = f"{alias}_{full_name[1:15]}"
    items.append(alias)
    body = "".join(f"\n    {item}," for item in items) + "\n"
    text = text[: match.start(2)] + body + text[match.end(2) :]
    package = _package_of(directory, root)
    line = f"from {package}.{full_name} import MIGRATION as {alias}\n"
    if len(line) > 101:  # keep within the scaffold's 100-column ruff limit
        line = f"from {package}.{full_name} import (\n    MIGRATION as {alias},\n)\n"
    import_re = rf"^from {re.escape(package)}\.m\d+\S* import (?:\([^)]*\)\n|.*\n)"
    imports = list(re.finditer(import_re, text, re.M))
    if imports:
        pos = imports[-1].end()
    else:
        anchor = re.search(r"^MIGRATIONS\b", text, re.M)
        pos = anchor.start() if anchor is not None else len(text)
        line = f"{line}\n"
    init.write_text(text[:pos] + line + text[pos:], encoding="utf-8")
    return True


class MakeMigrationCommand:
    """Generate a new timestamped migration module and register it in ``MIGRATIONS``."""

    name = "make:migration"
    with_startup_hooks = False
    description = "Create a new timestamped migration file (create_<table> / add_<col>_to_<t>)."
    usage = _USAGE

    async def handle(self, c: ConsoleContext) -> int:
        positional = positional_args(c.args, value_flags=("--dir",))
        if not positional:
            c.error(f"Usage: {_USAGE}")
            return 1
        raw_name = positional[0]
        snake = snake_case(raw_name) if _MIGRATION_NAME_RE.match(raw_name) else ""
        if not snake:
            c.error(f"Invalid migration name {raw_name!r}; use letters, digits, and underscores.")
            return 1
        clock = getattr(c.app, "clock", None)
        now = clock.now() if clock is not None else date_now()
        return generate_migration(c, target_dir(c, "app/migrations"), snake, now)


def generate_migration(
    c: ConsoleContext, directory: Path, snake: str, now: datetime, *, columns: str = ""
) -> int:
    """Create + register a migration, reporting on ``c``; returns the exit code."""
    try:
        path, full_name = create_migration_file(directory, snake, now=now, columns=columns)
    except FileExistsError as exc:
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
