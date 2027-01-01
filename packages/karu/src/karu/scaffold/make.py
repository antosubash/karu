"""Built-in ``make:*`` code generators (model, handler, test, listener, command, seeder, extras)."""

from __future__ import annotations

from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import click

from karu._internal.fs import resolve_app_root
from karu.console._click import ValueOption
from karu.console.command import Command, ConsoleContext
from karu.dates import now as date_now
from karu.scaffold import _stubs
from karu.scaffold._common import app_kind
from karu.scaffold._fields import (
    FIELD_HELP,
    MODEL_NAMES,
    Field,
    Target,
    find_target,
    import_lines,
    parse_fields,
)
from karu.scaffold._make_base import (
    CLASS_NAME_RE,
    SimpleMake,
    class_name,
    database_dir,
    display_path,
    import_path,
    is_keyword,
    make_params,
    module_defining,
    package_of,
    snake_case,
    target_dir,
    uses_flat_layout,
    write_new_file,
)
from karu.scaffold._make_migration import MakeMigrationCommand, generate_migration
from karu.scaffold._make_test import guarded_test, sign_in_of
from karu.scaffold._make_user import USER_FACTORY_STATES, USER_HINT, USER_METHODS, user_fields
from karu.scaffold._registry import append_listener, export_class
from karu.scaffold.make_extras import (
    MakeAgentCommand,
    MakeMailCommand,
    MakeNotificationCommand,
    MakePolicyCommand,
    MakeWorkflowCommand,
)
from karu.scaffold.make_package import MakePackageCommand
from karu.strings.inflect import plural, singular

__all__ = [
    "MakeAgentCommand",
    "MakeCommandCommand",
    "MakeEventCommand",
    "MakeHandlerCommand",
    "MakeListenerCommand",
    "MakeMailCommand",
    "MakeMigrationCommand",
    "MakeModelCommand",
    "MakeNotificationCommand",
    "MakePackageCommand",
    "MakePolicyCommand",
    "MakeSeederCommand",
    "MakeTestCommand",
    "MakeWorkflowCommand",
    "make_commands",
]


# What a JSON handler can have: the router's verb, and whether the route names one record.
_JSON_ACTIONS = {
    "index": ("get", False),
    "store": ("post", False),
    "show": ("get", True),
    "update": ("put", True),
    "destroy": ("delete", True),
}


# The column that TeamOwned maps. The table of teams isn't the app's, so only this names it.
_TEAM_COLUMN = '    t.ulid("team_id").constrained("teams").index()\n'


def _model_source(
    name: str, table: str, fields: Sequence[Field], imports: set[str], *, team: bool = False
) -> str:
    related = [field.type for field in fields if field.target is not None]
    orm = "from sqlalchemy.orm import Mapped, mapped_column"
    core = ["ForeignKey"] if related else []
    if any(field.type == "string" for field in fields):
        core.append("String")
    if related:
        orm += ", relationship"
    if core:
        orm = f"from sqlalchemy import {', '.join(core)}\n{orm}"
    lines = []
    for field in fields:
        options = ""
        if related.count(field.type) > 1:  # which of the columns is this relation's?
            options += f"foreign_keys=[{field.name}], "
        if field.type == name:
            options += f'remote_side="{name}.id", '
        lines.append(field.model(options))
    python = [line for field in fields for line in field.imports()]
    methods = ""
    mixins = "orm.Timestamps"
    if team:
        python.append("from karu_contrib.teams import TeamOwned")
        mixins = f"TeamOwned, {mixins}"
    if name == "User":
        python.append("from karu.dates import now")
        orm += ", validates"
        methods = USER_METHODS
    standard = import_lines(line for line in python if "karu" not in line)
    dates = import_lines(line for line in python if "karu" in line)
    return _stubs.MODEL.format(
        name=name,
        table=table,
        mixins=mixins,
        python_imports=f"{standard}\n" if standard else "",
        sqlalchemy_imports=f"{orm}\n",
        dates_import=dates,
        model_imports=import_lines(imports),
        fields="".join(lines) + methods,
        enums="".join(field.enum_class() for field in fields),
    )


def _factory_source(name: str, module: str, fields: Sequence[Field]) -> str:
    own = {}
    if name == "User":  # a row that can sign in: an address of its own, and verified
        own = {
            "email": '"email": f"{fake.uuid4()}@example.com"',
            "password": '"password": ""',
            "email_verified_at": '"email_verified_at": now()',
        }
    entries = [
        entry
        for field in fields
        if (entry := own.get(field.name) or field.factory(name)) is not None
    ]
    definition = f"        return {{{', '.join(entries)}}}\n"
    if len(definition) > 100:
        lines = "".join(f"            {_fitting(entry)},\n" for entry in entries)
        definition = f"        return {{\n{lines}        }}\n"
    if "fake." not in definition:
        definition = f"        del fake\n{definition}"
    needed = [f.name for f in fields if f.target is not None and not f.nullable]
    about = f"``await {name}Factory().count(3).create_many()`` saves three."
    if needed:
        about = f"``create()`` needs {' and '.join(needed)}."
    theirs = [field for field in fields if field.name not in own]
    imports = {line for field in theirs for line in field.factory_imports()}
    typing, states = "TYPE_CHECKING, Any", ""
    if name == "User":
        imports.add("from karu.dates import now")
        typing, states = "TYPE_CHECKING, Any, Self", USER_FACTORY_STATES
        if not needed:
            about = "``await UserFactory().create()`` saves a verified user."
        about += (
            "\n\n    The empty password fits no login: to sign in through a form, pass\n"
            "    ``password=await app.hasher.make(...)``."
        )
    enums = [field.enum for field in fields if field.enum and not field.nullable]
    return _stubs.FACTORY.format(
        name=name,
        model_module=module,
        model_names=_import_names(module, sorted([name, *enums])),
        python_imports=import_lines(line for line in imports if "karu" not in line),
        karu_imports=import_lines(line for line in imports if "karu" in line),
        about=about,
        definition=definition,
        typing=typing,
        states=states,
    )


def _fitting(entry: str) -> str:
    """A factory's entry, with its value on its own line when the line would be too long."""
    if len(entry) + 13 <= 100:  # its indent and comma
        return entry
    key, _, value = entry.partition(": ")
    return f"{key}: (\n                {value}\n            )"


def _import_names(module: str, names: Sequence[str]) -> str:
    """What follows ``from module import``, one name a line when it is too long for one."""
    joined = ", ".join(names)
    if len(f"from {module} import {joined}") <= 100:
        return joined
    return "(\n" + "".join(f"    {name},\n" for name in names) + ")"


class MakeModelCommand:
    """Generate a model, optionally with its create-table migration and factory."""

    name = "make:model"
    with_startup_hooks = False
    description = f"Create a model class. {FIELD_HELP}"
    params = make_params(
        click.Argument(["fields"], nargs=-1),
        click.Option(["-m", "--migration"], is_flag=True, help="Also create its migration."),
        click.Option(["-f", "--factory"], is_flag=True, help="Also create its factory."),
        ValueOption(["--table"], help="Table name, instead of the plural of the model's."),
        click.Option(
            ["--team"], is_flag=True, help="Each team has its own rows (karu-contrib[teams])."
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        name = class_name(c)
        if name is None:
            return 1
        snake = snake_case(name)
        table = c.params["table"] or plural(snake)
        team = c.params["team"]
        if team and find_spec("karu_contrib.teams") is None:
            c.error(
                "--team needs karu-contrib[teams], with TeamsPackage turned on in app/bootstrap.py."
            )
            return 1
        if team and name == "User":
            c.error("An account belongs to no single team: leave out --team.")
            return 1
        models_dir = target_dir(c, "app/models")
        root = resolve_app_root(c.app)
        custom = c.params["directory"] is not None
        package = package_of(models_dir, root) if custom else "app.models"
        imports: set[str] = set()

        def find(target: str) -> Target:
            if target == name:
                return Target(name, table)
            found, folder = find_target(target, [models_dir, root / "app" / "models"])
            path = import_path(package if folder == models_dir else "app.models", found.module)
            imports.add(f"from {path} import {target}")
            return found

        try:
            default = [] if name == "User" else ["name"]
            taken = MODEL_NAMES | {"team", "team_id"} if team else MODEL_NAMES
            fields = parse_fields(c.params["fields"] or default, find, taken=taken, own=name)
            if name == "User":
                fields = user_fields(fields)
        except ValueError as exc:
            c.error(str(exc))
            return 1
        app_dir = models_dir.parent
        base = models_dir / "base.py"
        if not base.exists() and not write_new_file(c, base, _stubs.MODEL_BASE):
            return 1
        source = _model_source(name, table, fields, imports, team=team)
        if not write_new_file(c, models_dir / f"{snake}.py", source):
            return 1
        module = import_path(package, snake)
        self._export(c, models_dir, module, name)
        if name == "User":
            c.info(USER_HINT)
        if c.params["factory"]:
            factory = _factory_source(name, module, fields)
            factory_path = database_dir(app_dir, "factories") / f"{snake}_factory.py"
            if not write_new_file(c, factory_path, factory):
                return 1
        if team and not c.params["migration"]:
            c.info(f"Its migration needs: {_TEAM_COLUMN.strip()}")
        if c.params["migration"]:
            clock = getattr(c.app, "clock", None)
            now = clock.now() if clock is not None else date_now()
            directory = database_dir(app_dir, "migrations")
            return generate_migration(
                c, directory, f"create_{table}", now, fields=fields, columns=_TEAM_COLUMN * team
            )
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
    params = make_params(
        ValueOption(
            ["--actions"],
            help=f"Actions of a JSON handler, e.g. index,show,store: {', '.join(_JSON_ACTIONS)}.",
        )
    )
    directory = "app/handlers"

    def _actions(self, c: ConsoleContext) -> list[str]:
        """The actions of ``--actions``, in the order of a resource's routes."""
        asked = {name.strip() for name in (c.params["actions"] or "index").split(",")}
        return [*(a for a in _JSON_ACTIONS if a in asked), *sorted(asked - set(_JSON_ACTIONS))]

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        if c.params["actions"] is None:
            return None
        if unknown := [a for a in self._actions(c) if a not in _JSON_ACTIONS]:
            known = ", ".join(_JSON_ACTIONS)
            return f"Unknown action {unknown[0]!r}: use {known}."
        if self._page(c, snake_case(name)) is not None:
            return "--actions writes a JSON handler: start its name with Api, e.g. ApiPosts."
        return None

    def _page(self, c: ConsoleContext, snake: str) -> tuple[Path, str, str] | None:
        """The page's path, its stub and the handler stub; ``None`` for a JSON handler."""
        resources = resolve_app_root(c.app) / "resources"
        if snake.startswith("api_"):
            return None
        kind = app_kind(resources.parent)
        if kind == "react":
            page = resources / "js" / "pages" / _component(snake) / "Index.tsx"
            translated = (resources / "js" / "hooks" / "useI18n.ts").is_file()
            stub = _stubs.PAGE if translated else _stubs.PAGE_UNTRANSLATED
            return page, stub, _stubs.HANDLER_PAGE
        if kind == "ssr":
            views = resources / "views"
            return views / "pages" / snake / "index.html", _stubs.VIEW, _stubs.HANDLER_VIEW
        return None

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del name
        page = self._page(c, snake)
        slug = snake.removeprefix("api_").replace("_", "-")
        if page is None:
            return _stubs.json_handler(slug, self._actions(c))
        return page[2].format(
            slug=snake.removeprefix("api_").replace("_", "-"),
            routes="api" if page is None else "web",
            module=snake,
            page=_component(snake),
        )

    def companions(self, c: ConsoleContext, snake: str) -> tuple[tuple[Path, str], ...]:
        page = self._page(c, snake)
        if page is None:
            return ()
        path, stub, _ = page
        return ((path, stub.format(title=snake.replace("_", " ").capitalize())),)

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        """Say how to route it: where a route belongs is the app's choice."""
        slug = path.stem.removeprefix("api_").replace("_", "-")
        if self._page(c, path.stem) is None:  # named apart from the pages of the same resource
            routes = "api"
            one = "{" + singular(path.stem.removeprefix("api_")) + "}"
            lines = [
                f'router.{verb}("/{slug}{f"/{one}" if item else ""}", {path.stem}.{action})'
                f'.name("api.{slug}.{action}")'
                for action in self._actions(c)
                for verb, item in (_JSON_ACTIONS[action],)
            ]
        else:
            routes = "web"
            lines = [f'router.resource("{slug}", {path.stem}, only=["index"])']
        test_name = _component(path.stem) if "_" in name else name
        c.info(f"Route it, e.g. in app/routes/{routes}.py: {'; '.join(lines)}")
        c.info(f"Then test it: make:test {test_name}")
        return True


def _component(snake: str) -> str:
    """The folder of a resource's pages: ``blog_posts`` has ``BlogPosts/Index``."""
    return snake.title().replace("_", "")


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
        shared = shared and c.params["directory"] is None
        snake = snake.removeprefix("test_")
        path, guard = _tested_route(c, snake)
        if guard is not None:
            root = resolve_app_root(c.app) if shared else None
            return guarded_test(name, snake, path, guard, root=root)
        stub = _stubs.TEST_WITH_CLIENT if shared else _stubs.TEST
        return stub.format(name=name, snake=snake, path=path)

    def hint(self, name: str, snake: str) -> str | None:
        del name, snake
        return "Run it with: uv run pytest"


def _tested_route(c: ConsoleContext, snake: str) -> tuple[str, str | None]:
    """The page or endpoint of the handler of that name, and the sign-in its route asks for.

    The path is ``/up`` when a test can't reach the handler: a parameter or a domain would fail a
    plain request.
    """
    names = (snake, f"api_{snake}")
    modules = {f"app.handlers.{name}" for name in names}
    routes = [
        route
        for route in c.require_app()._router.routes
        if "GET" in route.methods
        and "{" not in route.pattern.raw
        and not route.domain
        and getattr(route.handler, "__module__", None) in modules
    ]
    for route in routes:
        if (guard := sign_in_of(route.middleware)) != "unknown":
            return route.pattern.raw, guard
    handlers = resolve_app_root(c.app) / "app" / "handlers"
    if any((handlers / f"{name}.py").is_file() for name in names):
        c.warning(
            f"The {snake} handler has no GET route that a plain test can reach, "
            "so the test only requests /up."
        )
    return "/up", None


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

    def _event(self, c: ConsoleContext) -> tuple[str, str]:
        """The event's module and class name."""
        event: str = c.params["event"]
        found = module_defining(resolve_app_root(c.app) / "app" / "events", event)
        return found or snake_case(event), event

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del name
        module, event = self._event(c)
        return _stubs.LISTENER.format(
            func=snake, event_module=import_path("app.events", module), event=event
        )

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        del name
        module, event = self._event(c)
        if not CLASS_NAME_RE.fullmatch(event) or not event[:1].isupper() or is_keyword(event):
            return f"Invalid event {event!r}: use the name of a class, e.g. PostPublished."
        events = resolve_app_root(c.app) / "app" / "events"
        if (events / f"{module}.py").exists() and module_defining(events, event) is None:
            return f"app/events/{module}.py has no class {event}. Add it, or use the right name."
        return None

    def companions(self, c: ConsoleContext, snake: str) -> tuple[tuple[Path, str], ...]:
        del snake
        module, event = self._event(c)
        path = resolve_app_root(c.app) / "app" / "events" / f"{module}.py"
        return ((path, _stubs.EVENT.format(name=event)),)

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        root = resolve_app_root(c.app)
        module, event = self._event(c)
        init = path.parent / "__init__.py"
        if path.parent.resolve() != self.default_dir(root).resolve() or not init.is_file():
            return False
        text = append_listener(
            init.read_text(encoding="utf-8"),
            package="app.listeners",
            module=f"app.listeners.{path.stem}",
            name=path.stem,
            event_module=import_path("app.events", module),
            event=event,
        )
        if text is None:
            return False
        init.write_text(text, encoding="utf-8")
        c.info(f"Registered it in {display_path(init, c)}")
        return True

    def hint(self, name: str, snake: str) -> str | None:
        del name
        return f"List it as (<Event>, {snake}) in LISTENERS in app/listeners/__init__.py"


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

    def full_name(self, name: str) -> str:
        # Not the model's own name, which the module imports to make its rows.
        return f"{name.removesuffix('Seeder') or name}Seeder"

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
        MakeAgentCommand(),
        MakePolicyCommand(),
        MakePackageCommand(),
    )
