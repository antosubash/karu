"""Add generated classes to the registry tuples an app lists in ``app/bootstrap.py``."""

from __future__ import annotations

import ast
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


def _find_tuple(tree: ast.Module, registry: str) -> tuple[ast.stmt, ast.Tuple] | None:
    """The module-level ``registry = (...)`` statement and its tuple."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Tuple) and any(
            isinstance(t, ast.Name) and t.id == registry for t in targets
        ):
            return node, value
    return None


def _lines(text: str) -> list[str]:
    """Lines as the parser counts them (``str.splitlines`` also splits on form feeds etc.)."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _origins(tree: ast.Module, package: str, name: str) -> set[str | None]:
    """Modules ``name`` is imported from at the top level; ``None`` is any other binding."""
    origins: set[str | None] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = f"{package}.{node.module}" if node.level == 1 else node.module
            for item in node.names:
                if (item.asname or item.name) == name:
                    origins.add(source if item.name == name and node in tree.body else None)
        elif isinstance(node, ast.Import):
            if any((item.asname or item.name.split(".")[0]) == name for item in node.names):
                origins.add(None)
        elif (
            isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name == name
        ) or (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == name):
            origins.add(None)
    return origins


def _offset(text: str, line: int, column: int) -> int:
    """Index in ``text`` of an ``ast`` position (1-based line, UTF-8 byte column)."""
    lines = _lines(text)
    prefix = lines[line - 1].encode("utf-8")[:column].decode("utf-8")
    return sum(map(len, lines[: line - 1])) + len(prefix)


def _insert_import(text: str, package: str, module: str, statement: str, registry: str) -> str:
    """Place ``statement`` among the package's own imports, keeping them sorted."""
    tree = ast.parse(text)
    lines = _lines(text)
    own = [
        (node.module, node.lineno - 1, node.end_lineno or node.lineno)
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith(f"{package}.")
    ]
    if not own:
        found = _find_tuple(tree, registry)
        at = found[0].lineno - 1 if found is not None else len(lines)
        statement = f"{statement}\n"
    else:
        at = next((start for name, start, _ in own if name > module), own[-1][2])
    return "".join((*lines[:at], statement, *lines[at:]))


def _append_item(text: str, value: ast.Tuple, item: str) -> str | None:
    """Add ``item`` at the end of the tuple literal, keeping any comments in it."""
    start = _offset(text, value.lineno, value.col_offset)
    end = _offset(text, value.end_lineno or value.lineno, value.end_col_offset or 0)
    if text[start] != "(" or text[end - 1] != ")":
        return None  # written without parentheses
    body = text[start + 1 : end - 1]
    if "#" not in body:
        entries = [ast.get_source_segment(text, element) or "" for element in value.elts]
        prefix = start + 1 - (text.rfind("\n", 0, start) + 1)
        if not entries and prefix + len(item) + 2 <= _LINE_LIMIT:
            body = f"{item},"  # how ruff formats a one-item tuple
        else:
            body = "".join(f"\n    {entry}," for entry in (*entries, item)) + "\n"
    else:
        if value.elts:
            last = value.elts[-1]
            cut = _offset(text, last.end_lineno or 1, last.end_col_offset or 0) - start - 1
            tail = body[cut:]
            if "," not in re.sub(r"#.*", "", tail):
                tail = f",{tail}"
            body = body[:cut] + tail
        body = f"{body.rstrip()}\n    {item},\n"
    return text[: start + 1] + body + text[end - 1 :]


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

    Returns ``None`` when ``text`` has no such tuple, already uses the name for something else,
    or cannot be edited safely. An entry that is already listed is left as it is. ``call``
    appends an instance (``Name()``) instead of the class.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    found = _find_tuple(tree, registry)
    origins = _origins(tree, package, name) if alias is None else set()
    if found is None or origins - {module}:
        return None
    value = found[1]
    item = f"{alias or name}()" if call else (alias or name)
    listed = [ast.unparse(element) for element in value.elts]
    if item in listed:
        return text
    updated = _append_item(text, value, item)
    if updated is None:
        return None
    try:
        if not origins:
            statement = _import_statement(module, name, alias)
            updated = _insert_import(updated, package, module, statement, registry)
        check = _find_tuple(ast.parse(updated), registry)
    except SyntaxError:
        return None
    if check is None or [ast.unparse(e) for e in check[1].elts] != [*listed, item]:
        return None
    return updated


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
