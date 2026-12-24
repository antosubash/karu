"""Source templates for the ``make:*`` generators (formatted with ``str.format``)."""

from __future__ import annotations

__all__ = [
    "COMMAND",
    "FACTORY",
    "HANDLER",
    "LISTENER",
    "MIGRATION_ALTER",
    "MIGRATION_BLANK",
    "MIGRATION_CREATE",
    "MODEL",
    "MODEL_BASE",
    "SEEDER",
    "TEST",
    "TEST_WITH_CLIENT",
]

MODEL_BASE = '''"""The base class of every model in this app."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import DeclarativeBase


class Base(orm.Model, DeclarativeBase):
    """Models inherit from this class, so that they know each other's tables."""
'''

MODEL = '''"""{name} model."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class {name}(orm.Timestamps, Base):
    """A persisted row of the ``{table}`` table."""

    __tablename__ = "{table}"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
'''

FACTORY = '''"""Factory producing {name} rows for tests and seeders."""

from __future__ import annotations

from typing import Any

from karu.factory import Factory

from {model_module} import {name}


class {name}Factory(Factory[{name}]):
    """``await {name}Factory().count(3).create_many()`` inside an app scope."""

    model = {name}

    def definition(self, fake: Any) -> dict[str, Any]:
        return {{"name": fake.name()}}
'''

MIGRATION_CREATE = '''"""Migration: {snake}."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define(t: Blueprint) -> None:
    t.id()
{columns}    t.timestamps_tz()


async def up(schema: Schema) -> None:
    """Create the {table} table."""
    await schema.create("{table}", _define)


MIGRATION = Migration(name="{full_name}", up=up)
'''

MIGRATION_ALTER = '''"""Migration: {snake}."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define(t: Blueprint) -> None:
    t.string("{column}", 255).nullable()


async def up(schema: Schema) -> None:
    """Alter the {table} table."""
    await schema.alter("{table}", _define)


MIGRATION = Migration(name="{full_name}", up=up)
'''

MIGRATION_BLANK = '''"""Migration: {snake}."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    """Apply the {snake} schema change (migrations are forward-only)."""
    _ = schema


MIGRATION = Migration(name="{full_name}", up=up)
'''

HANDLER = '''"""{name} HTTP handlers.

Register in app/routes/web.py or app/routes/api.py, e.g.::

    router.get("/{slug}", {module}.index).name("{slug}.index")
    router.get("/{slug}/{{id}}", {module}.show).name("{slug}.show")
"""

from __future__ import annotations

from karu.web import Request, Response, json_response


async def index(request: Request) -> Response:
    """List {slug}."""
    del request
    return json_response({{"data": []}})


async def show(request: Request) -> Response:
    """Show one item by its ``{{id}}`` route parameter."""
    return json_response({{"id": request.path_params["id"]}})
'''

TEST = '''"""Tests for {name}."""

from __future__ import annotations

from karu.testing import TestClient

from app.bootstrap import create_options


async def test_{snake}() -> None:
    async with TestClient(create_options()) as client:
        response = await client.get("/up")
        response.assert_ok()
'''

TEST_WITH_CLIENT = '''"""Feature tests for {name}."""

from __future__ import annotations

from karu.testing import TestClient


async def test_{snake}(client: TestClient) -> None:
    response = await client.get("/up")
    response.assert_ok()
'''

LISTENER = '''"""{name} event listener.

Add it to ``LISTENERS`` in app/listeners/__init__.py::

    ({event}, {func})
    # or, from a register hook: registrar.listen({event}, {func}, queued=True)
"""

from __future__ import annotations

from typing import Any


async def {func}(event: Any) -> None:
    """Handle a dispatched {event}."""
    del event
'''

COMMAND = '''"""The `{command}` console command."""

from __future__ import annotations

import click
from karu.console import ConsoleContext


class {name}:
    """Describe what {command} does; ``COMMANDS`` in app/commands lists it."""

    name = "{command}"
    description = "Describe what {command} does."
    params = (click.Option(["--dry-run"], is_flag=True, help="Show what would change."),)

    async def handle(self, c: ConsoleContext) -> int:
        if c.params["dry_run"]:
            c.info("Dry run: nothing changed.")
            return 0
        c.info("{command} finished.")
        return 0
'''

SEEDER = '''"""The `{snake}` database seeder (``python main.py db:seed --seeder={snake}``)."""

from __future__ import annotations

from karu.db import DB
from karu.seed import seeder


async def _run(db: DB) -> None:
    """Insert rows, e.g. ``await UserFactory().count(10).create_many(db=db)``."""
    del db


{name} = seeder("{snake}", _run)
'''
