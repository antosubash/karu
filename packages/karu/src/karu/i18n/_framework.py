"""List the messages that Karu itself shows, for the ``karu`` translation domain."""

from __future__ import annotations

import ast
import functools
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Final

from karu._internal.errors import HttpError
from karu.i18n._extract import Message, function_name, scan_calls
from karu.i18n._pydantic import pydantic_messages

__all__ = ["framework_messages"]

_NAMES: Final = {"tr": 1, "trn": 2}


def _framework_code() -> list[ast.Module]:
    root = Path(__file__).resolve().parent.parent
    return [
        ast.parse(path.read_bytes())
        for path in sorted(root.rglob("*.py"))
        if "_starter_template" not in path.parts
    ]


def _http_errors(classes: Collection[ast.ClassDef]) -> set[str]:
    """Return the names of ``HttpError`` and its subclasses, also those not imported yet."""
    names = {HttpError.__name__}
    while True:
        found = {c.name for c in classes if any(function_name(base) in names for base in c.bases)}
        if found <= names:
            return names
        names |= found


def _http_details(modules: Collection[ast.Module]) -> Iterator[str]:
    """Yield what HTTP errors tell visitors.

    The exceptions keep the English text, for logs, and ``translate_detail`` translates it when
    it's shown. That is why no ``tr()`` call marks these texts.
    """
    nodes = [node for module in modules for node in ast.walk(module)]
    errors = _http_errors([n for n in nodes if isinstance(n, ast.ClassDef)])
    for node in nodes:
        match node:
            case ast.Call(func=func, args=[ast.Constant(value=str(text)), *_]):
                if function_name(func) in errors:
                    yield text
            case ast.AnnAssign(target=ast.Name("default_detail"), value=ast.Constant(str(text))):
                yield text
            case ast.Assign(targets=[ast.Name("default_detail")], value=ast.Constant(str(text))):
                yield text
            case _:
                pass


@functools.cache
def framework_messages() -> tuple[Message, ...]:
    """Return every message in the ``karu`` domain, without duplicates, sorted by text."""
    found: dict[str, Message] = {}
    modules = _framework_code()
    for module in modules:
        for _, name, strings in scan_calls(module, _NAMES):
            if strings is not None:
                plural = strings[1] if name == "trn" else None
                found.setdefault(strings[0], Message(strings[0], plural=plural))
    for text in _http_details(modules):
        found.setdefault(text, Message(text))
    for singular, plural in pydantic_messages():
        found.setdefault(singular, Message(singular, plural=plural))
    return tuple(sorted(found.values(), key=lambda m: m.msgid))
