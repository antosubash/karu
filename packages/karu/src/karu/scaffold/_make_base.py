"""Shared helpers for ``make:*`` generators: naming, target paths and output."""

from __future__ import annotations

import keyword
import re
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu.console._args import flag_value, positional_args
from karu.console.command import ConsoleContext

__all__ = [
    "CLASS_NAME_RE",
    "class_name",
    "display_path",
    "ensure_package",
    "pluralize",
    "snake_case",
    "target_dir",
    "write_new_file",
]

CLASS_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_VALUE_FLAGS = ("--dir", "--table", "--event", "--command")


def snake_case(raw: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    s2 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s1)
    return re.sub(r"_+", "_", s2).lower().strip("_")


def pluralize(word: str) -> str:
    """Naive English plural for table names (``category`` -> ``categories``)."""
    if re.search(r"[^aeiou]y$", word):
        return word[:-1] + "ies"
    if re.search(r"(s|x|z|ch|sh)$", word):
        return word + "es"
    return word + "s"


def class_name(c: ConsoleContext, usage: str) -> str | None:
    """The validated ``<Name>`` positional argument (prints usage/error and returns None)."""
    pos = positional_args(c.args, value_flags=_VALUE_FLAGS)
    if not pos:
        c.error(f"Usage: {usage}")
        return None
    raw = pos[0]
    name = raw[:1].upper() + raw[1:]
    if not CLASS_NAME_RE.fullmatch(name) or keyword.iskeyword(raw):
        c.error(f"Invalid name {raw!r}: use letters, digits and underscores (e.g. BlogPost).")
        return None
    return name


def target_dir(c: ConsoleContext, default: str) -> Path:
    """``--dir`` when given, else ``<app root>/<default>``."""
    raw = flag_value(c.args, "--dir")
    return Path(raw) if raw else resolve_app_root(c.app) / default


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
