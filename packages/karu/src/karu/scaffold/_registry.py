"""Add generated classes to the registry tuples an app lists in ``app/bootstrap.py``."""

from __future__ import annotations

import re
from pathlib import Path

__all__ = ["append_entry", "register_class"]

_LINE_LIMIT = 100


def _import_statement(module: str, name: str, alias: str | None) -> str:
    target = name if alias is None else f"{name} as {alias}"
    line = f"from {module} import {target}\n"
    if len(line) > _LINE_LIMIT + 1:
        return f"from {module} import (\n    {target},\n)\n"
    return line


def _insert_import(text: str, package: str, module: str, statement: str, registry: str) -> str:
    """Place ``statement`` among the package's own imports, keeping them sorted."""
    pattern = rf"^from ({re.escape(package)}\.\S+) import (?:\([^)]*\)\n|.*\n)"
    own = list(re.finditer(pattern, text, re.M))
    if not own:
        anchor = re.search(rf"^{registry}\b", text, re.M)
        pos = anchor.start() if anchor is not None else len(text)
        return f"{text[:pos]}{statement}\n{text[pos:]}"
    later = next((m for m in own if m.group(1) > module), None)
    pos = later.start() if later is not None else own[-1].end()
    return text[:pos] + statement + text[pos:]


def append_entry(
    text: str,
    registry: str,
    *,
    package: str,
    module: str,
    name: str,
    alias: str | None = None,
    call: bool = False,
) -> str | None:
    """Return ``text`` with ``name`` imported and appended to the ``registry`` tuple.

    Returns ``None`` when ``text`` has no such tuple. An entry that is already listed is left
    as it is. ``call`` appends an instance (``Name()``) instead of the class.
    """
    tuple_re = re.compile(rf"^({registry}\b[^=\n]*=\s*\()((?:[^()]|\(\))*)(\))", re.M)
    match = tuple_re.search(text)
    if match is None:
        return None
    item = f"{alias or name}()" if call else (alias or name)
    items = [i.strip() for i in match.group(2).split(",") if i.strip()]
    if item in items:
        return text
    entries = (*items, item)
    inline = f"{item},"
    if len(entries) == 1 and len(match.group(1)) + len(inline) + 1 <= _LINE_LIMIT:
        body = inline  # how ruff formats a one-item tuple
    else:
        body = "".join(f"\n    {entry}," for entry in entries) + "\n"
    text = text[: match.start(2)] + body + text[match.end(2) :]
    statement = _import_statement(module, name, alias)
    return _insert_import(text, package, module, statement, registry)


def register_class(
    directory: Path, registry: str, *, package: str, stem: str, name: str, call: bool = False
) -> bool:
    """Add ``name`` to ``registry`` in ``directory/__init__.py``; ``False`` when it has none."""
    init = directory / "__init__.py"
    if not init.is_file():
        return False
    text = append_entry(
        init.read_text(encoding="utf-8"),
        registry,
        package=package,
        module=f"{package}.{stem}",
        name=name,
        call=call,
    )
    if text is None:
        return False
    init.write_text(text, encoding="utf-8")
    return True
