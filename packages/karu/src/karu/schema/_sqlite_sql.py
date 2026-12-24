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
    rf"\bconstraint\s+(?P<name>{_QUOTED.pattern}|[\w$]+)\s+unique\s*(?=\()|{_TOKEN.pattern}",
    re.IGNORECASE,
)


def _listed_columns(sql: str) -> list[str]:
    """Return the names in the parentheses that ``sql`` starts with."""
    names: list[str] = []
    for match in re.finditer(rf"{_QUOTED.pattern}|[\w$]+|[,)]", sql):
        if match[0] == ")":
            break
        if match[0] != ",":
            names.append(_unquoted(match[0]))
    return names


def unique_constraints(conn: Any, table: str) -> list[dict[str, Any]]:
    """List the unique constraints of a table on any database.

    SQLAlchemy finds one constraint per set of columns on SQLite, and mixes up quoted names. So
    SQLite says here which columns are unique, and the SQL of the table only gives the names.
    """
    found: list[dict[str, Any]] = [
        dict(rule) for rule in sa.inspect(conn).get_unique_constraints(table)
    ]
    if conn.dialect.name != "sqlite":
        return found
    enforced: dict[tuple[str, ...], list[str]] = {}
    for index in conn.exec_driver_sql(f"PRAGMA index_list({quote(table)})").mappings().all():
        if index["origin"] == "u":
            info = conn.exec_driver_sql(f"PRAGMA index_info({quote(index['name'])})")
            on = [row["name"] for row in info.mappings()]
            enforced[tuple(name.lower() for name in on)] = on
    sql = _TOKEN.sub(
        lambda m: " " if m[0].startswith(("--", "/*")) else m[0], table_sql(conn, table)
    )
    named: list[dict[str, Any]] = []
    for match in _UNIQUE.finditer(sql):
        if match["name"]:
            key = tuple(name.lower() for name in _listed_columns(sql[match.end() :]))
            if key in enforced:
                named.append({"name": _unquoted(match["name"]), "column_names": enforced[key]})
    unnamed = [rule for rule in found if rule["name"] is None]
    known = [rule["column_names"] for rule in (*unnamed, *named)]
    rest = [{"name": None, "column_names": on} for on in enforced.values() if on not in known]
    return [*unnamed, *rest, *named]
