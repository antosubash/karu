"""``make:*`` code generators (model, handler, test, listener, command, seeder)."""

from __future__ import annotations

from karu.console._args import flag_value, has_flag
from karu.console.command import Command, ConsoleContext
from karu.date import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._make_base import (
    class_name,
    pluralize,
    snake_case,
    target_dir,
    write_new_file,
)
from karu.scaffold._make_migration import MakeMigrationCommand, generate_migration
from karu.scaffold.make_extras import (
    MakeMailCommand,
    MakeNotificationCommand,
    MakePolicyCommand,
    MakeWorkflowCommand,
)

__all__ = [
    "MakeCommandCommand",
    "MakeHandlerCommand",
    "MakeListenerCommand",
    "MakeMailCommand",
    "MakeMigrationCommand",
    "MakeModelCommand",
    "MakeNotificationCommand",
    "MakePolicyCommand",
    "MakeSeederCommand",
    "MakeTestCommand",
    "MakeWorkflowCommand",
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
            factory_path = app_dir / "factories" / f"{snake}_factory.py"
            if not write_new_file(c, factory_path, factory):
                return 1
        if has_flag(c.args, "-m") or has_flag(c.args, "--migration"):
            clock = getattr(c.app, "clock", None)
            now = clock.now() if clock is not None else date_now()
            columns = '    t.string("name", 255)\n'
            directory = app_dir / "migrations"
            return generate_migration(c, directory, f"create_{table}", now, columns=columns)
        return 0


class _SimpleMake:
    """Base for one-file generators: ``<Name>`` -> ``<dir>/<snake>.py``."""

    name = ""
    with_startup_hooks = False
    description = ""
    usage = ""
    directory = ""
    package = True

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        raise NotImplementedError

    def filename(self, snake: str) -> str:
        return f"{snake}.py"

    def hint(self, name: str, snake: str) -> str | None:
        del name, snake
        return None

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c, self.usage)
        if name is None:
            return 1
        snake = snake_case(name)
        path = target_dir(c, self.directory) / self.filename(snake)
        if not write_new_file(c, path, self.render(c, name, snake), package=self.package):
            return 1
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
    description = "Create a pytest module using TestClient under tests/."
    usage = "make:test <Name> [--dir=<path>]"
    directory = "tests"
    package = False

    def filename(self, snake: str) -> str:
        return f"test_{snake.removeprefix('test_')}.py"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _stubs.TEST.format(name=name, snake=snake.removeprefix("test_"))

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


class MakeCommandCommand(_SimpleMake):
    """Generate a console command class."""

    name = "make:command"
    description = "Create a console command class under app/commands."
    usage = "make:command <Name> [--command=<app:name>] [--dir=<path>]"
    directory = "app/commands"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        base = snake.removesuffix("_command").replace("_", "-") or snake
        command = flag_value(c.args, "--command") or f"app:{base}"
        return _stubs.COMMAND.format(name=name, command=command)

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(commands=({name}(),)) (from app.commands.{snake} import {name})"
        )


class MakeSeederCommand(_SimpleMake):
    """Generate a database seeder."""

    name = "make:seeder"
    description = "Create a database seeder under app/seeders."
    usage = "make:seeder <Name> [--dir=<path>]"
    directory = "app/seeders"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c
        return _stubs.SEEDER.format(name=name, snake=snake.removesuffix("_seeder"))

    def hint(self, name: str, snake: str) -> str | None:
        return f"Register it: Options(seeders=({name},)) (from app.seeders.{snake} import {name})"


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
        MakeNotificationCommand(),
        MakeWorkflowCommand(),
        MakeMailCommand(),
        MakePolicyCommand(),
    )
