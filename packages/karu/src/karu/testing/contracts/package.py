"""The standard shape of a reusable package, checked by registering it on an app of its own.

The rules and one complete example are in the app skill ``building-packages``.
"""

from __future__ import annotations

import dataclasses
import importlib
import re
from collections.abc import AsyncGenerator, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from karu._internal.callables import call_with_accepted
from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.db import DB
from karu.migrate import Migrator
from karu.options import Options
from karu.package import Package, Registrar
from karu.queue.job import job_name_of
from karu.routing import Router
from karu.routing.matcher import validate_routes
from karu.workflow.types import workflow_name_of

__all__ = ["contract_package"]


async def contract_package(package: Package, *, env: Mapping[str, str] | None = None) -> None:
    """Check that a package has the standard shape and can't clash with an app or a neighbor.

    ``env`` holds the settings that the package needs to start. Its migrations run on an
    in-memory SQLite database, unless ``env`` has another ``DB_URL``.
    """
    parts = type(package).__module__.split(".")
    if parts[0] == "karu_contrib" and len(parts) >= 2:
        module, name = f"{parts[0]}.{parts[1]}", parts[1]
    else:
        module = parts[0]
        name = module.removeprefix("karu_")
    problems = list(_class_problems(package, module, name))
    settings = _RecordedEnv(read_testing_env(env)._values)
    app = App(Options(env=read_testing_env(env), packages=(package,)))
    own = _OwnItems(settings, app.config)
    own.run_package(package)
    problems += _setting_problems(settings.read, name)
    problems += _name_problems(own, module, name)
    problems += _route_problems(own, name)
    if own.migration_items:
        # Like the migrate command: without startup hooks, which may need these tables.
        await app._startup(hooks=False)
        try:
            async with app.scope():
                problems += [problem async for problem in _table_problems(app.db, own, name)]
        finally:
            await app._shutdown()
    if problems:
        found = "\n".join(f"- {problem}" for problem in dict.fromkeys(problems))
        raise AssertionError(
            f"{module} differs from the standard for packages in {len(problems)} place(s). The "
            f"rules, with an example, are in .agents/skills/building-packages/SKILL.md.\n{found}"
        )


class _RecordedEnv(Env):
    """Remembers which settings a package asks for."""

    __slots__ = ("read",)

    def __init__(self, values: Mapping[str, str]) -> None:
        super().__init__(values)
        self.read: set[str] = set()
        self._values = _RecordedValues(self._values, self.read)


class _RecordedValues(dict[str, str]):
    def __init__(self, values: Mapping[str, str], read: set[str]) -> None:
        super().__init__(values)
        self._read = read

    def get(self, key: object, default: Any = None, /) -> Any:
        self._read.add(str(key))
        return super().get(str(key), default)

    def __contains__(self, key: object) -> bool:
        self._read.add(str(key))
        return super().__contains__(key)


class _OwnItems(Registrar):
    """What one package registers, without the packages that it brings along."""

    def packages(self, *pkgs: Package, fallback: bool = False) -> None:
        del pkgs, fallback


def _class_problems(package: Package, module: str, name: str) -> Iterator[str]:
    cls = type(package)
    wanted = name.title().replace("_", "") + "Package"
    root = importlib.import_module(module)
    if module == name:
        yield f"name the module karu_{name}, and the distribution karu-{name.replace('_', '-')}"
    if cls.__name__.lower() != wanted.lower():
        yield f"name the class {wanted}, not {cls.__name__}"
    if getattr(root, cls.__name__, None) is not cls:
        yield f"export {cls.__name__} from {module}/__init__.py"
    params = vars(cls).get("__dataclass_params__")
    if not dataclasses.is_dataclass(cls) or params is None or not params.frozen:
        yield f"make {cls.__name__} a dataclass(frozen=True, slots=True), its options are fields"
    if not (Path(str(root.__file__)).parent / "py.typed").is_file():
        yield f"add an empty {module}/py.typed, so that type checkers read its types"


def _setting_problems(read: Iterable[str], name: str) -> Iterator[str]:
    for key in sorted(read):
        if not key.startswith(f"{name.upper()}_"):
            yield f"start the setting {key} with {name.upper()}_, or read Karu's own from r.config"


def _name_problems(own: Registrar, module: str, name: str) -> Iterator[str]:
    """Names that are shared by the whole app start with the package's name."""
    dashed = name.replace("_", "-")
    named = [
        *(("command", command.name, f"{dashed}:publish") for command in own.command_items),
        *(("seeder", seeder.name, f"{name}_demo") for seeder in own.seeder_items),
        *(("tick", tick.name, f"{name}.prune") for tick in own.tick_items),
        *(("workflow", workflow_name_of(flow), f"{name}.sync") for flow in own.workflow_items),
        *(("job", job_name_of(job), f"{name}.sync") for job in own.job_items),
        *(
            ("listener", listener.name, f"{name}.on_paid")
            for listener in own.listener_items
            if listener.queued and listener.name
        ),
    ]
    for kind, items in (
        ("feature", own.feature_items),
        ("rate limiter", own.rate_limiter_items),
        ("notification channel", own.notification_channel_items),
        ("disk", own.disk_items),
        ("mailer", own.mailer_items),
        ("queue connection", own.queue_connection_items),
        ("view namespace", own.view_namespaces),
        ("asset namespace", own.vendor_asset_dirs),
    ):
        named += [(kind, item, name if "namespace" in kind else f"{dashed}.main") for item in items]
    for kind, item, example in named:
        if not _belongs(item, name) and not item.startswith(f"{module}."):
            yield f"start the name of the {kind} {item!r} with the package's, like {example!r}"
    for pattern, _ in own.channel_items:
        visibility, _, rest = pattern.partition("-")
        if visibility not in ("private", "presence") or not _belongs(rest, name):
            yield f"name the channel {pattern!r} like 'private-{dashed}.{{id}}'"
    for migration in own.migration_items:
        if not re.fullmatch(rf"{name}_\d{{4}}_[a-z0-9_]+", migration.name):
            yield f"name the migration {migration.name!r} like '{name}_0001_create_{name}'"


def _belongs(item: str, name: str) -> bool:
    return re.fullmatch(rf"{name}([_.:/].*)?", item.replace("-", "_")) is not None


def _route_problems(own: Registrar, name: str) -> Iterator[str]:
    for hook in (*own.web_hooks, *own.api_hooks, *own.bare_hooks):
        router = Router()
        call_with_accepted(hook, router, own.config)
        for route in validate_routes(router.routes)[0]:
            if not _belongs(route.name, name):
                uri, example = route.pattern.raw, f"{name.replace('_', '-')}.index"
                yield f"name the route {uri} like {example!r}, not {route.name!r}"


async def _table_problems(db: DB, own: Registrar, name: str) -> AsyncGenerator[str]:
    before = set(await Migrator(db, ()).schema.tables())
    migrator = Migrator(db, own.migration_items)
    await migrator.run()
    tables = set(await migrator.schema.tables()) - before - {migrator.table}
    for table in sorted(tables):
        if not _belongs(table, name):
            yield f"start the name of the table {table!r} with {name!r}"
        keys = await migrator.schema._inspect(
            lambda inspector, table=table: inspector.get_foreign_keys(table), "LIST FOREIGN KEYS"
        )
        for key in keys:
            if key["referred_table"] not in tables:
                yield (
                    f"drop the foreign key from {table!r} to {key['referred_table']!r}: a "
                    "package's migrations run before the app's, so keep the id in an indexed column"
                )
