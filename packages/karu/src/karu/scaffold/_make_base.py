"""Shared helpers for ``make:*`` generators: naming, target paths and output."""

from __future__ import annotations

import keyword
import re
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu.console._args import flag_value, positional_args
from karu.console.command import ConsoleContext
from karu.str.inflect import plural

__all__ = [
    "CLASS_NAME_RE",
    "class_name",
    "database_dir",
    "display_path",
    "ensure_package",
    "pluralize",
    "snake_case",
    "target_dir",
    "uses_flat_layout",
    "write_new_file",
]

CLASS_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_VALUE_FLAGS = ("--dir", "--table", "--event", "--command")


def snake_case(raw: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    s2 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s1)
    return re.sub(r"_+", "_", s2).lower().strip("_")


def pluralize(word: str) -> str:
    """English plural for table names (``category`` -> ``categories``)."""
    return plural(word)


def class_name(c: ConsoleContext, usage: str, *, prefix: str = "") -> str | None:
    """The validated ``<Name>`` positional argument (prints usage/error and returns None).

    ``prefix`` is what the generator puts before the name in the module it writes.
    """
    pos = positional_args(c.args, value_flags=_VALUE_FLAGS)
    if not pos:
        c.error(f"Usage: {usage}")
        return None
    raw = pos[0]
    name = raw[:1].upper() + raw[1:]
    if not CLASS_NAME_RE.fullmatch(name):
        c.error(f"Invalid name {raw!r}: use letters, digits and underscores (e.g. BlogPost).")
        return None
    if any(keyword.iskeyword(prefix + word) for word in (name, snake_case(name))):
        c.error(f"Invalid name {raw!r}: it is a Python keyword, so it cannot name a module.")
        return None
    return name


def target_dir(c: ConsoleContext, default: str | Path) -> Path:
    """``--dir`` when given, else ``<app root>/<default>``."""
    raw = flag_value(c.args, "--dir")
    return Path(raw) if raw else resolve_app_root(c.app) / default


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
