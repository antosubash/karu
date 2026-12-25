"""Shared helpers for ``make:*`` generators: naming, target paths and output."""

from __future__ import annotations

import ast
import keyword
import re
from pathlib import Path
from typing import Any

import click

from karu._internal.fs import resolve_app_root
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.scaffold._registry import register_class

__all__ = [
    "CLASS_NAME_RE",
    "SimpleMake",
    "class_name",
    "database_dir",
    "display_path",
    "ensure_package",
    "import_path",
    "is_keyword",
    "make_params",
    "module_defining",
    "package_of",
    "snake_case",
    "target_dir",
    "uses_flat_layout",
    "write_new_file",
]

CLASS_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def make_params(*options: click.Parameter) -> tuple[click.Parameter, ...]:
    """The ``NAME`` argument and ``--dir`` option of every generator, plus its own options."""
    return (
        click.Argument(["name"]),
        *options,
        ValueOption(
            ["--dir", "directory"],
            type=click.Path(file_okay=False, path_type=Path),
            help="Where to write the file, instead of its usual folder.",
        ),
    )


def snake_case(raw: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    s2 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s1)
    return re.sub(r"_+", "_", s2).lower().strip("_")


def is_keyword(name: str, *, prefix: str = "") -> bool:
    """Whether a class called ``name``, or its module, would be named like a Python keyword."""
    return any(keyword.iskeyword(prefix + word) for word in (name, snake_case(name)))


def module_defining(folder: Path, name: str) -> str | None:
    """The module in ``folder`` that has a class called ``name``, whatever its file is called."""
    for path in sorted(folder.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        if any(isinstance(node, ast.ClassDef) and node.name == name for node in tree.body):
            return path.stem
    return None


def package_of(directory: Path, root: Path | None) -> str:
    """The dotted name of a folder of code."""
    resolved = directory.resolve()
    if root is not None and resolved.is_relative_to(root.resolve()):
        return ".".join(resolved.relative_to(root.resolve()).parts)
    return ".".join(resolved.parts[-2:])


def import_path(package: str, module: str) -> str:
    """Where to import from what ``module`` of ``package`` defines."""
    return package if module == "__init__" else f"{package}.{module}".lstrip(".")


def class_name(c: ConsoleContext, *, prefix: str = "") -> str | None:
    """The validated ``NAME`` argument (prints an error and returns None).

    ``prefix`` is what the generator puts before the name in the module it writes.
    """
    raw: str = c.params["name"]
    name = raw[:1].upper() + raw[1:]
    if not CLASS_NAME_RE.fullmatch(name):
        c.error(f"Invalid name {raw!r}: use letters, digits and underscores (e.g. BlogPost).")
        return None
    if is_keyword(name, prefix=prefix):
        c.error(f"Invalid name {raw!r}: it is a Python keyword, so it cannot name a module.")
        return None
    return name


def target_dir(c: ConsoleContext, default: str | Path) -> Path:
    """``--dir`` when given, else ``<app root>/<default>``."""
    return c.params["directory"] or resolve_app_root(c.app) / default


def uses_flat_layout(app_dir: Path) -> bool:
    """Whether an app keeps ``migrations`` directly in ``app/``, as before ``app/database``."""
    return (app_dir / "migrations").is_dir() and not (app_dir / "database" / "migrations").is_dir()


def database_dir(app_dir: Path, kind: str) -> Path:
    """Where ``app_dir`` keeps its migrations, seeders or factories."""
    nested = app_dir / "database" / kind
    if nested.is_dir():
        return nested
    flat = app_dir / kind
    return flat if flat.is_dir() or uses_flat_layout(app_dir) else nested


def display_path(path: Path, c: ConsoleContext) -> str:
    """``path`` relative to the app root (or the cwd) when possible, for short output."""
    resolved = path.resolve()
    for base in (resolve_app_root(c.app), Path.cwd()):
        try:
            return str(resolved.relative_to(base.resolve()))
        except ValueError:
            continue
    return str(path)


def ensure_package(directory: Path) -> None:
    """Create ``directory`` (and an empty ``__init__.py`` under ``app/``-style packages)."""
    directory.mkdir(parents=True, exist_ok=True)
    if directory.parent.name == "database":
        ensure_package(directory.parent)
    init = directory / "__init__.py"
    if not init.exists():
        init.write_text("", encoding="utf-8")


def write_new_file(c: ConsoleContext, path: Path, content: str, *, package: bool = True) -> bool:
    """Write ``path`` unless it exists (``--force`` overwrites). Reports errors on ``c``."""
    if path.exists() and not c.force:
        c.error(f"{display_path(path, c)} already exists (pass --force to overwrite).")
        return False
    if package:
        ensure_package(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    c.info(f"Created {display_path(path, c)}")
    return True


def _mentions(path: Path, value: str) -> bool:
    """Whether the Python file at ``path`` contains the string literal ``value``."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Constant) and n.value == value for n in ast.walk(tree))


class SimpleMake:
    """Base for one-file generators: ``<Name>`` -> ``<dir>/<snake>.py``."""

    name = ""
    with_startup_hooks = False
    description = ""
    params: tuple[click.Parameter, ...] = make_params()
    directory = ""
    package = True
    registry: str | None = None
    registers_instance = False
    module_prefix = ""

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        raise NotImplementedError

    def full_name(self, name: str) -> str:
        """The name to generate, e.g. with the suffix that this kind of class always has."""
        return name

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        """Why this can't be generated yet, such as a class it needs that does not exist."""
        del c, name
        return None

    def companions(self, c: ConsoleContext, snake: str) -> tuple[tuple[Path, str], ...]:
        """Other files that the new one needs, with their content. Existing ones are kept."""
        del c, snake
        return ()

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
        name = class_name(c, prefix=self.module_prefix)
        if name is None:
            return 1
        name = self.full_name(name)
        snake = snake_case(name)
        refusal = self.refusal(c, name)
        if refusal is not None:
            c.error(refusal)
            return 1
        directory = target_dir(c, self.default_dir(resolve_app_root(c.app)))
        path = directory / self.filename(snake)
        if not self.name_is_free(c, path, snake):
            return 1
        if not write_new_file(c, path, self.render(c, name, snake), package=self.package):
            return 1
        for needed, content in self.companions(c, snake):
            if not needed.exists():
                write_new_file(c, needed, content, package=needed.suffix == ".py")
        if self.register(c, path, name):
            return 0
        hint = self.hint(name, snake)
        if hint:
            c.info(hint)
        return 0
