"""The standard shape of an app's modules, checked against the running app.

The rules and one example of each kind are in the app's ``building-modules`` skill.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from karu import orm
from karu._internal.fs import resolve_app_root
from karu.auth import Ability
from karu.factory import Factory
from karu.notification import Notification
from karu.queue.job import job_name_of
from karu.routing.resource import RESOURCE_ACTIONS
from karu.testing.contracts._unused import Code, unused_pages, unused_templates
from karu.workflow import Workflow

if TYPE_CHECKING:
    from karu.app import App

__all__ = ["contract_app_structure"]

_TOP_LEVEL = frozenset(
    {"__init__", "bootstrap", "middleware", "roles", "services", "settings", "theme"}
)
_MIGRATION_NAME = re.compile(r"m\d{14}_[a-z0-9_]+")
_PAGE_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte")

type _Problem = tuple[str, str]  # a path from the app's root, and what to do about it


def contract_app_structure(app: App, *, exempt: Iterable[str] = ()) -> None:
    """Check that every module under ``app/`` has the standard shape and is really used.

    ``exempt`` lists files and folders that may differ, as paths from the app's root, e.g.
    ``["app/handlers/legacy.py"]``. An entry that hides nothing is a problem too, so that the
    list only gets shorter.
    """
    allowed = {path.strip("/"): False for path in exempt}
    lines = []
    for path, advice in sorted(set(_problems(app))):
        covering = [entry for entry in allowed if path == entry or path.startswith(f"{entry}/")]
        allowed.update(dict.fromkeys(covering, True))
        if not covering:
            lines.append(f"{path}: {advice}")
    lines += [
        f"{path}: remove it from exempt, it has no problem" for path in allowed if not allowed[path]
    ]
    if lines:
        found = "\n".join(f"- {line}" for line in lines)
        raise AssertionError(
            f"The app differs from its standards in {len(lines)} place(s). The rules, with "
            f"examples, are in .agents/skills/building-modules/SKILL.md.\n{found}"
        )


def _problems(app: App) -> Iterator[_Problem]:
    root = resolve_app_root(app)
    files = sorted((root / "app").rglob("*.py"))
    if not files:
        raise AssertionError(f"Found no code in {root / 'app'}. Set Options(base_path=...).")
    code = Code.read(root)
    for path in files:
        relative = path.relative_to(root)
        folder = "/".join(relative.parts[1:-1])
        name = relative.as_posix()
        if folder == "":
            if path.stem not in _TOP_LEVEL:
                yield name, f"move it to the folder of its kind: {', '.join(_KINDS)}"
            continue
        kind = _KINDS.get(folder)
        if kind is None:
            if folder != "database":
                yield name, f"app/{folder}/ is not a standard folder; use {', '.join(_KINDS)}"
            continue
        if path.stem == "__init__":
            continue
        try:
            module = importlib.import_module(".".join(relative.with_suffix("").parts))
        except Exception as exc:
            yield name, f"make it importable, it raises {type(exc).__name__}: {exc}"
            continue
        for advice in kind(app, module, path.stem):
            yield name, advice
        for wanted, advice in _rendered(app, root, path):
            yield name, f"{advice}: {wanted}"
        unused = _expected_in_use(module, folder, path.stem)
        besides = (name, "app/models/__init__.py")
        if unused and not any(code.mentions(one, besides=besides) for one in unused):
            yield name, f"nothing uses {unused[-1]}; use it, or delete the file"
        if folder == "handlers" and not _has_test(root, path.stem):
            yield f"tests/feature/test_{path.stem}.py", f"write it, to test {name}"
    for page in unused_pages(root, code, framework="Error"):
        yield page, "no code renders it and nothing imports it; delete it"
    for template in unused_templates(root, code):
        yield template, "no code or template names it; delete it"


def _expected_in_use(module: ModuleType, folder: str, stem: str) -> list[str]:
    """For a kind that nothing lists: the names of which other code has to mention one.

    Those are what the file defines under its own name, a class after a function.
    """
    if folder != "blocks" and not (folder == "models" and stem.endswith("_policy")):
        return []
    named = {
        name: value
        for name, value in vars(module).items()
        if name[0] != "_" and _plain(name) == _plain(stem) and _is_own(module, value)
    }
    if any(_is_subclass(value, orm.Model) for value in named.values()):
        return []
    return sorted(named, key=lambda name: name[:1].isupper())


def _has_test(root: Path, stem: str) -> bool:
    folder = root / "tests" / "feature"
    return (folder / f"test_{stem}.py").is_file() or any(folder.glob(f"test_{stem}_*.py"))


def _rendered(app: App, root: Path, path: Path) -> Iterator[tuple[str, str]]:
    """The pages and templates that a module names, but that do not exist."""
    pages = root / "resources" / "js" / "pages"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = node.args[0]
        if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
            continue
        called = ast.unparse(node.func)
        if called == "inertia.render":
            if not any((pages / f"{name.value}{suffix}").is_file() for suffix in _PAGE_SUFFIXES):
                yield f"resources/js/pages/{name.value}.tsx", "it renders a page that is missing"
        elif called == "view" and not app.views.exists(name.value):
            yield f"resources/views/{name.value}.html", "it renders a template that is missing"


def _plain(name: str) -> str:
    return name.replace("_", "").lower()


def _named(module: ModuleType, stem: str) -> Any:
    """What the module defines under its own file's name, e.g. ``HTMLPage`` in html_page.py."""
    for name, value in vars(module).items():
        if name[0] != "_" and _plain(name) == _plain(stem) and _is_own(module, value):
            return value
    return None


def _is_own(module: ModuleType, value: Any) -> bool:
    if isinstance(value, type) or inspect.isfunction(value):
        return value.__module__ == module.__name__
    return not inspect.ismodule(value)


def _camel(stem: str) -> str:
    return stem.title().replace("_", "")


def _is_frozen(value: Any) -> bool:
    return (
        isinstance(value, type)
        and dataclasses.is_dataclass(value)
        and "__dataclass_params__" in vars(value)  # else only its parent is a dataclass
        and vars(value)["__dataclass_params__"].frozen
    )


def _is_subclass(value: Any, base: type) -> bool:
    return isinstance(value, type) and issubclass(value, base)


def _register_file(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app, stem
    if not inspect.isfunction(getattr(module, "register", None)):
        yield "define one public function called register"


def _function(module: ModuleType, stem: str) -> Any:
    """The function called ``stem``, before a class of the same name, such as what it returns."""
    value = vars(module).get(stem)
    return value if inspect.isfunction(value) and _is_own(module, value) else _named(module, stem)


def _action(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    if not inspect.iscoroutinefunction(_function(module, stem)):
        yield f"define `async def {stem}(...)`, the one thing this file does"


def _any(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    if _named(module, stem) is None:
        yield f"define what this file is for as {stem} or {_camel(stem)}"


def _command(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    if stem == "schedule":
        yield from _register_file(app, module, stem)
        return
    found = _named(module, stem)
    if not isinstance(found, type) or not hasattr(found, "handle"):
        yield f"define class {_camel(stem)} with name, description and async def handle"
    elif not any(isinstance(command, found) for command in app.commands):
        yield f"list {found.__name__}() in COMMANDS in app/commands/__init__.py"


def _event(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    if not _is_frozen(_named(module, stem)):
        yield f"define class {_camel(stem)} as a dataclass(frozen=True, slots=True)"


def _factory(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    if not stem.endswith("_factory") or not _is_subclass(_named(module, stem), Factory):
        yield "define class <Model>Factory(Factory[<Model>]) in <model>_factory.py"


def _handlers(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    router = app._router
    routed = {id(route.handler) for route in router.routes} | {id(router.fallback_handler)}
    public = {
        name: value
        for name, value in vars(module).items()
        if inspect.isfunction(value) and _is_own(module, value) and not name.startswith("_")
    }
    if not public:
        yield f"define at least one handler for {stem}, or delete the file"
    if others := [name for name in public if name not in RESOURCE_ACTIONS]:
        yield (
            f"only {', '.join(RESOURCE_ACTIONS)} may be public, not {', '.join(others)}; use a "
            f"sub-resource, like store in published_posts.py, or start a helper's name with _"
        )
    for name in public.keys() - others:
        value = public[name]
        if not inspect.iscoroutinefunction(value) or len(inspect.signature(value).parameters) != 1:
            yield f"write it as `async def {name}(request: Request) -> Response`"
        elif id(value) not in routed:
            yield f"no route leads to {name}; add router.resource(...) in app/routes/"


def _job(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    found = _named(module, stem)
    if not isinstance(found, type) or not hasattr(found, "handle"):
        yield f"define class {_camel(stem)} with @job, @dataclass(slots=True) and handle"
    elif job_name_of(found) not in app.queue.registry.names():
        yield f"list {found.__name__} in JOBS in app/jobs/__init__.py"


def _takes_one_arg(fn: Callable[..., Any]) -> bool:
    try:
        inspect.signature(fn).bind(None)
    except TypeError:
        return False
    return True


def _listener(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    found = _function(module, stem)
    if (
        not inspect.isfunction(found)
        or inspect.isgeneratorfunction(found)
        or inspect.isasyncgenfunction(found)
        or not _takes_one_arg(found)
    ):
        yield (
            f"define `def {stem}(event: <Event>) -> None` or "
            f"`async def {stem}(event: <Event>) -> None`"
        )
    elif not any(entry.handler is found for entry in app.events.registrations()):
        yield f"list (<Event>, {stem}) in LISTENERS in app/listeners/__init__.py"


def _mail(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    found = _named(module, stem)
    if not _is_frozen(found) or not hasattr(found, "build"):
        yield f"define class {_camel(stem)} as a frozen dataclass with build(self) -> Email"


def _migration(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    migration = getattr(module, "MIGRATION", None)
    if not _MIGRATION_NAME.fullmatch(stem):
        yield "name it m<YYYYMMDDHHMMSS>_<what_it_does>.py, as make:migration does"
    elif getattr(migration, "name", None) != stem:
        yield f'define MIGRATION = Migration(name="{stem}", up=up)'
    else:
        names = [listed.name for listed in app.options.migrations]
        if stem not in names:
            yield "list it in MIGRATIONS in app/database/migrations/__init__.py"
        elif any(_MIGRATION_NAME.fullmatch(n) and n > stem for n in names[: names.index(stem)]):
            yield "list it before the migrations with a later time in MIGRATIONS"


def _model(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    found = _named(module, stem)
    if stem.endswith("_policy") and not _is_subclass(found, orm.Model):
        members = vars(found).values() if isinstance(found, type) else ()
        if not any(isinstance(member, Ability) for member in members):
            yield f"define class {_camel(stem)} whose attributes are auth.Ability(...)"
    elif not _is_subclass(found, orm.Model):
        yield f"define the model as class {_camel(stem)}"
    elif found.__name__ not in getattr(importlib.import_module("app.models"), "__all__", ()):
        yield f"export {found.__name__} in __all__ of app/models/__init__.py"


def _notification(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    del app
    if not _is_subclass(_named(module, stem), Notification):
        yield f"define class {_camel(stem)}(Notification)"


def _seeder(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    found = _named(module, stem)
    if found is None or not hasattr(found, "run"):
        yield f'define {_camel(stem)} = seeder("<name>", <async function>)'
    elif not any(entry is found for entry in app.seeders):
        yield f"list {_camel(stem)} in SEEDERS in app/database/seeders/__init__.py"


def _workflow(app: App, module: ModuleType, stem: str) -> Iterator[str]:
    found = _named(module, stem)
    if not _is_subclass(found, Workflow):
        yield f"define class {_camel(stem)}(Workflow)"
    elif found not in app.workflows.registered_workflows():
        yield f"list {found.__name__} in WORKFLOWS, passed to Options(workflows=WORKFLOWS)"


_KINDS: dict[str, Callable[[App, ModuleType, str], Iterator[str]]] = {
    "actions": _action,
    "agents": _any,
    "blocks": _any,
    "commands": _command,
    "database/factories": _factory,
    "database/migrations": _migration,
    "database/seeders": _seeder,
    "events": _event,
    "features": _any,
    "handlers": _handlers,
    "jobs": _job,
    "listeners": _listener,
    "mails": _mail,
    "models": _model,
    "notifications": _notification,
    "routes": _register_file,
    "rules": _any,
    "workflows": _workflow,
}
