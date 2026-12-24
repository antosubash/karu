"""Built-in ``make:*`` code generators (model, handler, test, listener, command, seeder, extras)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from karu._internal.fs import resolve_app_root
from karu.console._click import ValueOption
from karu.console.command import Command, ConsoleContext
from karu.dates import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._make_base import (
    CLASS_NAME_RE,
    SimpleMake,
    class_name,
    database_dir,
    display_path,
    make_params,
    snake_case,
    target_dir,
    uses_flat_layout,
    write_new_file,
)
from karu.scaffold._make_migration import MakeMigrationCommand, generate_migration
from karu.scaffold._registry import append_listener, export_class
from karu.scaffold.make_extras import (
    MakeMailCommand,
    MakeNotificationCommand,
    MakePolicyCommand,
    MakeWorkflowCommand,
)
from karu.strings.inflect import plural

__all__ = [
    "MakeCommandCommand",
    "MakeEventCommand",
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
    description = "Create a model class."
    params = make_params(
        click.Option(["-m", "--migration"], is_flag=True, help="Also create its migration."),
        click.Option(["-f", "--factory"], is_flag=True, help="Also create its factory."),
        ValueOption(["--table"], help="Table name, instead of the plural of the model's."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c)
        if name is None:
            return 1
        snake = snake_case(name)
        table = c.params["table"] or plural(snake)
        models_dir = target_dir(c, "app/models")
        app_dir = models_dir.parent
        base = models_dir / "base.py"
        if not base.exists() and not write_new_file(c, base, _stubs.MODEL_BASE):
            return 1
        if not write_new_file(
            c, models_dir / f"{snake}.py", _stubs.MODEL.format(name=name, table=table)
        ):
            return 1
        module = f"app.models.{snake}"
        self._export(c, models_dir, module, name)
        if c.params["factory"]:
            factory = _stubs.FACTORY.format(name=name, model_module=module)
            factory_path = database_dir(app_dir, "factories") / f"{snake}_factory.py"
            if not write_new_file(c, factory_path, factory):
                return 1
        if c.params["migration"]:
            clock = getattr(c.app, "clock", None)
            now = clock.now() if clock is not None else date_now()
            columns = '    t.string("name", 255)\n'
            directory = database_dir(app_dir, "migrations")
            return generate_migration(c, directory, f"create_{table}", now, columns=columns)
        return 0

    def _export(self, c: ConsoleContext, models_dir: Path, module: str, name: str) -> None:
        """List the model in ``app/models/__init__.py``, or say how to."""
        init = models_dir / "__init__.py"
        text = init.read_text(encoding="utf-8")
        if c.params["directory"] is None:
            source = text if text.strip() else _stubs.MODELS_INIT
            updated = export_class(source, package="app.models", module=module, name=name)
            if updated is not None:
                init.write_text(updated, encoding="utf-8")
                c.info(f"Exported it from {display_path(init, c)}")
                return
        c.info(f"Export it from app/models/__init__.py: from {module} import {name}")


class MakeHandlerCommand(SimpleMake):
    """Generate a resource handler, with its first page in an app that has pages."""

    name = "make:handler"
    description = "Create a resource handler module, and its index page, under app/handlers."
    directory = "app/handlers"

    def _page(self, c: ConsoleContext, snake: str) -> tuple[Path, str, str] | None:
        """The page's path, its stub and the handler stub; ``None`` for a JSON handler."""
        root = resolve_app_root(c.app)
        if snake.startswith("api_"):
            return None
        pages = root / "resources" / "js" / "pages"
        if pages.is_dir():
            page = pages / snake.title().replace("_", "") / "Index.tsx"
            return page, _stubs.PAGE, _stubs.HANDLER_PAGE
        views = root / "resources" / "views"
        if views.is_dir():
            return views / "pages" / snake / "index.html", _stubs.VIEW, _stubs.HANDLER_VIEW
        return None

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del name
        page = self._page(c, snake)
        slug = snake.removeprefix("api_").replace("_", "-")
        return (_stubs.HANDLER_JSON if page is None else page[2]).format(
            slug=slug,
            routes="api" if page is None else "web",
            module=snake,
            page=snake.title().replace("_", ""),
        )

    async def handle(self, c: ConsoleContext) -> int:
        code = await super().handle(c)
        if code != 0:
            return code
        snake = snake_case(c.params["name"])
        page = self._page(c, snake)
        if page is not None and c.params["directory"] is None and not page[0].exists():
            title = snake.replace("_", " ").capitalize()
            write_new_file(c, page[0], page[1].format(title=title), package=False)
        return 0

    def hint(self, name: str, snake: str) -> str | None:
        slug = snake.removeprefix("api_").replace("_", "-")
        routes = "api" if snake.startswith("api_") else "web"
        return (
            f'Route it, e.g. in app/routes/{routes}.py: router.resource("{slug}", {snake}). '
            f"Then test it: make:test {name}"
        )


class MakeTestCommand(SimpleMake):
    """Generate a pytest module."""

    name = "make:test"
    description = "Create a pytest module using TestClient under tests/feature/."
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
        stub = _stubs.TEST_WITH_CLIENT if shared and c.params["directory"] is None else _stubs.TEST
        return stub.format(name=name, snake=snake.removeprefix("test_"))

    def hint(self, name: str, snake: str) -> str | None:
        del name, snake
        return "Run it with: uv run pytest"


class MakeEventCommand(SimpleMake):
    """Generate an event dataclass."""

    name = "make:event"
    description = "Create an event dataclass under app/events."
    directory = "app/events"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del c, snake
        return _stubs.EVENT.format(name=name)


class MakeListenerCommand(SimpleMake):
    """Generate an event listener, and its event when the app does not have it yet."""

    name = "make:listener"
    description = "Create an async event listener function under app/listeners."
    params = make_params(ValueOption(["--event"], required=True, help="Event class to listen for."))
    directory = "app/listeners"

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del name
        module, event = self._event(c)
        return _stubs.LISTENER.format(func=snake, event_module=module, event=event)

    def _event(self, c: ConsoleContext) -> tuple[str, str]:
        event: str = c.params["event"]
        return f"app.events.{snake_case(event)}", event

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        del name
        event = c.params["event"]
        if CLASS_NAME_RE.fullmatch(event) and event[:1].isupper():
            return None
        return f"Invalid event {event!r}: use the name of a class, e.g. PostPublished."

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        root = resolve_app_root(c.app)
        module, event = self._event(c)
        event_path = root / f"{module.replace('.', '/')}.py"
        if not event_path.exists():
            write_new_file(c, event_path, _stubs.EVENT.format(name=event))
        init = path.parent / "__init__.py"
        if path.parent.resolve() != self.default_dir(root).resolve() or not init.is_file():
            return False
        text = append_listener(
            init.read_text(encoding="utf-8"),
            package="app.listeners",
            module=f"app.listeners.{path.stem}",
            name=path.stem,
            event_module=module,
            event=event,
        )
        if text is None:
            return False
        init.write_text(text, encoding="utf-8")
        c.info(f"Registered it in {display_path(init, c)}")
        return True

    def hint(self, name: str, snake: str) -> str | None:
        del name
        return f"Add (<Event>, {snake}) to LISTENERS in app/listeners/__init__.py"


class MakeCommandCommand(SimpleMake):
    """Generate a console command class."""

    name = "make:command"
    description = "Create a console command class under app/commands."
    params = make_params(ValueOption(["--command"], help="Console name, instead of app:<name>."))
    directory = "app/commands"
    registry = "COMMANDS"
    registers_instance = True

    def runtime_name(self, c: ConsoleContext, snake: str) -> str:
        base = snake.removesuffix("_command").replace("_", "-") or snake
        return c.params["command"] or f"app:{base}"

    def registered(self, c: ConsoleContext) -> tuple[Any, ...]:
        return tuple(getattr(c.app, "commands", ()))

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        return _stubs.COMMAND.format(name=name, command=self.runtime_name(c, snake))

    def hint(self, name: str, snake: str) -> str | None:
        return (
            f"Register it: Options(commands=({name}(),)) (from app.commands.{snake} import {name})"
        )


class MakeSeederCommand(SimpleMake):
    """Generate a database seeder."""

    name = "make:seeder"
    description = "Create a database seeder under app/database/seeders."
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
        MakeEventCommand(),
        MakeListenerCommand(),
        MakeCommandCommand(),
        MakeSeederCommand(),
        MakeNotificationCommand(),
        MakeWorkflowCommand(),
        MakeMailCommand(),
        MakePolicyCommand(),
    )
