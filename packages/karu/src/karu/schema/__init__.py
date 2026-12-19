"""Dialect-neutral DDL blueprint DSL, Alembic-backed Schema runner, and DDL dumps."""

from karu.db import current
from karu.schema.blueprint import Blueprint
from karu.schema.columns import CheckDef, ColumnDef, ForeignKeyDef, IndexDef, VectorType
from karu.schema.dump import dump_schema, load_schema_dump, parse_dump_migrations
from karu.schema.runner import Schema

__all__ = [
    "Blueprint",
    "CheckDef",
    "ColumnDef",
    "ForeignKeyDef",
    "IndexDef",
    "Schema",
    "VectorType",
    "dump_schema",
    "load_schema_dump",
    "parse_dump_migrations",
    "schema",
]


def schema() -> Schema:
    """Return a Schema runner bound to the active UnitScope's DB."""
    return Schema(current())
