"""``make:*`` code generators (model, handler, test, listener, command, seeder)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from karu._internal.fs import resolve_app_root
from karu.console._args import flag_value, has_flag
from karu.console.command import Command, ConsoleContext
from karu.date import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._make_base import (
    class_name,
    database_dir,
    display_path,
    pluralize,
    snake_case,
    target_dir,
    uses_flat_layout,
    write_new_file,
)
from karu.scaffold._make_migration import MakeMigrationCommand, generate_migration
from karu.scaffold._registry import register_class

__all__ = [
    "MakeCommandCommand",
    "MakeHandlerCommand",
    "MakeListenerCommand",
    "MakeMigrationCommand",
    "MakeModelCommand",
    "MakeSeederCommand",
    "MakeTestCommand",
    "make_commands",
]


class MakeModelCommand:
    """Generate a model, optionally with its create-table migration and factory."""

    name = "make:model"
    with_startup_hooks = False
    description = "Create a model class (-m/--migration, -f/--factory, --table=<name>)."
    usage = "make:model <Name> [-m|--migration] [-f|--factory] [--table=<name>] [--dir=<path>]"

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c, self.usage)
        if name is None:
            return 1
        snake = snake_case(name)
        table = flag_value(c.args, "--table") or pluralize(snake)
        models_dir = target_dir(c, "app/models")
        app_dir = models_dir.parent
        if not write_new_file(
            c, models_dir / f"{snake}.py", _stubs.MODEL.format(name=name, table=table)
        ):
            return 1
        module = f"app.models.{snake}"
        c.info(f"Export it from app/models/__init__.py: from {module} import {name}")
        if has_flag(c.args, "-f") or has_flag(c.args, "--factory"):
            factory = _stubs.FACTORY.format(name=name, model_module=module)
            factory_path = database_dir(app_dir, "factories") / f"{snake}_factory.py"
            if not write_new_file(c, factory_path, factory):
                return 1
        if has_flag(c.args, "-m") or has_flag(c.args, "--migration"):
            clock = getattr(c.app, "clock", None)
            now = clock.now() if clock is not None else date_now()
            columns = '    t.string("name", 255)\n'
            directory = database_dir(app_dir, "migrations")
            return generate_migration(c, directory, f"create_{table}", now, columns=columns)
        return 0


def _mentions(path: Path, value: str) -> bool:
    """Whether the Python file at ``path`` contains the string literal ``value``."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Constant) and n.value == value for n in ast.walk(tree))


class _SimpleMake:
    """Base for one-file generators: ``<Name>`` -> ``<dir>/<snake>.py``."""

    name = ""
    with_startup_hooks = False
    description = ""
    usage = ""
    directory = ""
    package = True
    registry: str | None = None
    registers_instance = False
    module_prefix = ""

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        raise NotImplementedError

    def runtime_name(self, c: ConsoleContext, snake: str) -> str | None:
        """The unique name the generated object registers under, when it has one."""
        del c, snake
        return None

    def registered(self, c: ConsoleContext) -> tuple[Any, ...]:
        """The app's objects whose names must not clash with ``runtime_name``."""
        del c
        return ()

    def name_is_free(self, c: ConsoleContext, path: Path, snake: str) -> bool:
        """Report a clash that would stop the app from booting, before writing anything."""
        wanted = self.runtime_name(c, snake)
        if path.parent.resolve() != self.default_dir(resolve_app_root(c.app)).resolve():
            return True  # not registered automatically
        if wanted is None or all(item.name != wanted for item in self.registered(c)):
            return True
        if path.is_file() and _mentions(path, wanted):
            return True  # regenerating the file that owns the name
        c.error(f"The name {wanted!r} is already registered in this app; choose another one.")
        return False

    def filename(self, snake: str) -> str:
        return f"{snake}.py"

    def default_dir(self, app_root: Path) -> Path:
        return app_root / self.directory

    def hint(self, name: str, snake: str) -> str | None:
        """What to do next when the generated class was not registered automatically."""
        del name, snake
        return None

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        """List the new class in its package's registry tuple, when the app has one."""
        package_dir = self.default_dir(resolve_app_root(c.app))
        if self.registry is None or path.parent.resolve() != package_dir.resolve():
            return False
        package = ".".join(package_dir.relative_to(resolve_app_root(c.app)).parts)
        if not register_class(
            path.parent,
            self.registry,
            package=package,
            stem=path.stem,
            name=name,
            call=self.registers_instance,
        ):
            return False
        c.info(f"Registered it in {display_path(path.parent / '__init__.py', c)}")
        return True

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c, self.usage, prefix=self.module_prefix)
        if name is None:
            return 1
        snake = snake_case(name)
        directory = target_dir(c, self.default_dir(resolve_app_root(c.app)))
        path = directory / self.filename(snake)
        if not self.name_is_free(c, path, snake):
            return 1
        if not write_new_file(c, path, self.render(c, name, snake), package=self.package):
            return 1
        if self.register(c, path, name):
            return 0
        hint = self.hint(name, snake)
        if hint:
            c.info(hint)
        return 0


class MakeHandlerCommand(_SimpleMake):
    """Generate an HTTP handler module."""

    name = "make:handler"
    description = "Create an HTTP handler module (index/show) under app/handlers."
    usage = "make:handler <Name> [--dir=<path>]"
    directory = "app/handlers"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _stubs.HANDLER.format(name=name, module=snake, slug=snake.replace("_", "-"))


class MakeTestCommand(_SimpleMake):
    """Generate a pytest module."""

    name = "make:test"
    description = "Create a pytest module using TestClient under tests/feature/."
    usage = "make:test <Name> [--dir=<path>]"
    directory = "tests/feature"
    package = False
    module_prefix = "test_"

    def default_dir(self, app_root: Path) -> Path:
        return app_root / ("tests" if uses_flat_layout(app_root / "app") else self.directory)

    def filename(self, snake: str) -> str:
        return f"test_{snake.removeprefix('test_')}.py"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        conftest = resolve_app_root(c.app) / "tests" / "conftest.py"
        shared = conftest.is_file() and "def client(" in conftest.read_text(encoding="utf-8")
        stub = (
            _stubs.TEST_WITH_CLIENT if shared and not flag_value(c.args, "--dir") else _stubs.TEST
        )
        return stub.format(name=name, snake=snake.removeprefix("test_"))

    def hint(self, name: str, snake: str) -> str | None:
        del name, snake
        return "Run it with: uv run pytest"


class MakeListenerCommand(_SimpleMake):
    """Generate an event listener."""

    name = "make:listener"
    description = "Create an async event listener function under app/listeners."
    usage = "make:listener <Name> [--event=<EventClass>] [--dir=<path>]"
    directory = "app/listeners"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        event = flag_value(c.args, "--event") or "SomeEvent"
        return _stubs.LISTENER.format(name=name, func=snake, event=event)

    def hint(self, name: str, snake: str) -> str | None:
        del name
        return f"Add (<Event>, {snake}) to LISTENERS in app/listeners/__init__.py"


class MakeCommandCommand(_SimpleMake):
    """Generate a console command class."""

    name = "make:command"
    description = "Create a console command class under app/commands."
    usage = "make:command <Name> [--command=<app:name>] [--dir=<path>]"
    directory = "app/commands"
    registry = "COMMANDS"
    registers_instance = True

    def runtime_name(self, c: ConsoleContext, snake: str) -> str:
        base = snake.removesuffix("_command").replace("_", "-") or snake
        return flag_value(c.args, "--command") or f"app:{base}"

    def registered(self, c: ConsoleContext) -> tuple[Any, ...]:
        return tuple(getattr(c.app, "commands", ()))

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        return _stubs.COMMAND.format(name=name, command=self.runtime_name(c, snake))

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(commands=({name}(),)) (from app.commands.{snake} import {name})"
        )


class MakeSeederCommand(_SimpleMake):
    """Generate a database seeder."""

    name = "make:seeder"
    description = "Create a database seeder under app/database/seeders."
    usage = "make:seeder <Name> [--dir=<path>]"
    directory = "app/database/seeders"
    registry = "SEEDERS"

    def default_dir(self, app_root: Path) -> Path:
        return database_dir(app_root / "app", "seeders")

    def runtime_name(self, c: ConsoleContext, snake: str) -> str:
        del c
        return snake.removesuffix("_seeder")

    def registered(self, c: ConsoleContext) -> tuple[Any, ...]:
        return tuple(getattr(c.app, "seeders", ()))

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        return _stubs.SEEDER.format(name=name, snake=self.runtime_name(c, snake))

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(seeders=({name},)) (import {name} from the new {snake} module)"
        )


def make_commands() -> tuple[Command, ...]:
    """All ``make:*`` generators shipped with Karu (``make:job`` lives in ``karu.queue``)."""
    return (
        MakeMigrationCommand(),
        MakeModelCommand(),
        MakeHandlerCommand(),
        MakeTestCommand(),
        MakeListenerCommand(),
        MakeCommandCommand(),
        MakeSeederCommand(),
    )
