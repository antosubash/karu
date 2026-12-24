"""Reading the SQL that SQLite keeps of a table, where SQLAlchemy's reflection falls short."""

from __future__ import annotations

import re
from collections.abc import Generator
from typing import Any

import sqlalchemy as sa

from karu.db.errors import DialectCapabilityError

__all__ = [
    "columns_in",
    "generated_expression",
    "has_keyword",
    "quote",
    "table_sql",
    "unique_constraints",
]


def quote(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


#: Text and comments, in which words mean nothing.
_TEXT = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*[\s\S]*?\*/")


#: Keywords of expressions and indexes. SQLite refuses most of them as column names.
_KEYWORDS = frozenset(
    {
        "and",
        "as",
        "asc",
        "between",
        "case",
        "collate",
        "desc",
        "else",
        "end",
        "escape",
        "glob",
        "in",
        "is",
        "isnull",
        "like",
        "not",
        "notnull",
        "null",
        "or",
        "then",
        "when",
        "where",
    }
)
_QUOTED = re.compile(r'"((?:[^"]|"")+)"|`([^`]+)`|\[([^\]]+)\]')
_TOKEN = re.compile(rf"{_QUOTED.pattern}|{_TEXT.pattern}")
_COLUMN = re.compile(rf"{_QUOTED.pattern}|(\w+)(?!\w)(?!\s*\()")


def columns_in(sql: str) -> set[str]:
    """Return the names in ``sql`` that can be columns, in lower case."""
    found: set[str] = set()
    for *quoted, bare in _COLUMN.findall(_TEXT.sub(" ", sql)):
        found.add("".join(quoted).replace('""', '"').lower())
        if bare.lower() not in _KEYWORDS:
            found.add(bare.lower())
    return found


def has_keyword(sql: str, keyword: str) -> bool:
    bare = _QUOTED.sub(" ", _TEXT.sub(" ", sql))
    return re.search(rf"\b{keyword}\b", bare, re.IGNORECASE) is not None


def _to_closing_parenthesis(sql: str) -> str:
    """Cut ``sql`` where a parenthesis closes that it didn't open."""
    depth = 0
    for match in re.finditer(rf"{_TEXT.pattern}|[()]", sql):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if depth < 0:
            return sql[: match.start()]
    return sql


def _definitions(sql: str) -> Generator[str]:
    """Split the SQL of a table into its columns and constraints, without comments."""
    sql = _TOKEN.sub(lambda m: " " if m[0].startswith(("--", "/*")) else m[0], sql)
    depth = start = 0
    for match in re.finditer(rf"{_TOKEN.pattern}|[(),]", sql):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if match[0] == "(" and depth == 1:
            start = match.end()
        elif (match[0] == "," and depth == 1) or (match[0] == ")" and depth == 0):
            yield sql[start : match.start()]
            start = match.end()


_DEFINED_NAME = re.compile(rf"\s*({_TOKEN.pattern}|[\w$]+)")


def _unquoted(name: str) -> str:
    quote = name[0]
    if quote in "\"'`":
        return name[1:-1].replace(quote * 2, quote)
    return name[1:-1] if quote == "[" else name


def generated_expression(sql: str, column: str) -> str:
    """Return the expression of a generated column. SQLAlchemy confuses similar names."""
    for definition in _definitions(sql):
        name = _DEFINED_NAME.match(definition)
        if name and _unquoted(name[1]).lower() == column.lower():
            for match in re.finditer(rf"{_TOKEN.pattern}|\bas\s*\(", definition, re.IGNORECASE):
                if match[0].endswith("(") and match[0][:2].lower() == "as":
                    return _to_closing_parenthesis(definition[match.end() :])
    raise DialectCapabilityError(f"Cannot read the expression of generated column {column!r}.")


def table_sql(conn: Any, table: str) -> str:
    return (
        conn.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).scalar()
        or ""
    )


_UNIQUE = re.compile(
    rf"\s*constraint\s+({_QUOTED.pattern}|[\w$]+)\s+unique\s*\((?P<on>.*)\)[^)]*", re.I | re.S
)


def unique_constraints(conn: Any, table: str) -> list[dict[str, Any]]:
    """List the unique constraints of a table on any database.

    On SQLite, SQLAlchemy finds one constraint per set of columns, and mixes up quoted names.
    """
    inspector = sa.inspect(conn)
    found: list[dict[str, Any]] = [dict(rule) for rule in inspector.get_unique_constraints(table)]
    if conn.dialect.name != "sqlite":
        return found
    stored = {col["name"].lower(): col["name"] for col in inspector.get_columns(table)}
    named: list[dict[str, Any]] = []
    for definition in _definitions(table_sql(conn, table)):
        if match := _UNIQUE.fullmatch(definition):
            parts = (_DEFINED_NAME.match(part) for part in match["on"].split(","))
            columns = [stored[_unquoted(part[1]).lower()] for part in parts if part]
            named.append({"name": _unquoted(match[1]), "column_names": columns})
    return [*(rule for rule in found if rule["name"] is None), *named]
