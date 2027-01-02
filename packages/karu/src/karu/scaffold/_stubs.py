"""Source templates for the ``make:*`` generators (formatted with ``str.format``)."""

from __future__ import annotations

from collections.abc import Sequence

__all__ = [
    "COMMAND",
    "EVENT",
    "FACTORY",
    "HANDLER_PAGE",
    "HANDLER_VIEW",
    "LISTENER",
    "MIGRATION_ALTER",
    "MIGRATION_BLANK",
    "MIGRATION_CREATE",
    "MIGRATION_TABLES",
    "MODEL",
    "MODELS_INIT",
    "MODEL_BASE",
    "PAGE",
    "PAGE_AUTH",
    "PAGE_AUTH_UNTRANSLATED",
    "PAGE_UNTRANSLATED",
    "SEEDER",
    "TEST",
    "TEST_GUARDED",
    "TEST_WITH_CLIENT",
    "VIEW",
    "VIEW_AUTH",
    "WORKFLOWS_INIT",
    "json_handler",
]

MODEL_BASE = '''"""The base class of every model in this app."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import DeclarativeBase


class Base(orm.Model, DeclarativeBase):
    """Models inherit from this class, so that they know each other's tables."""
'''

MODELS_INIT = '''"""Database models, exported here so that relations find each other's classes."""

from app.models.base import Base

__all__ = ["Base"]
'''

MODEL = '''"""{name} model."""

from __future__ import annotations

{python_imports}from karu import orm
{dates_import}{sqlalchemy_imports}
{model_imports}

{enums}class {name}({mixins}, Base):
    """A persisted row of the ``{table}`` table."""

    __tablename__ = "{table}"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
{fields}'''

FACTORY = '''"""Factory producing {name} rows for tests and seeders."""

from __future__ import annotations

{python_imports}from typing import {typing}

{karu_imports}from karu.factory import Factory

from {model_module} import {model_names}

if TYPE_CHECKING:
    from faker import Faker


class {name}Factory(Factory[{name}]):
    """{about}"""

    model = {name}

    def definition(self, fake: Faker) -> dict[str, Any]:
{definition}{states}'''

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
{columns}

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

# The doubled braces are filled in last, with the name of the migration.
MIGRATION_TABLES = '''"""{title}."""

from __future__ import annotations

{imports}

async def up(schema: Schema) -> None:
    """{title}, where they are missing."""
    await {function}(schema)


MIGRATION = Migration(name="{{name}}", up=up)
'''

_HANDLER_HEAD = '''"""The {slug} resource, routed in app/routes/{routes}.py."""

from __future__ import annotations

'''

# Each action's docstring, what it returns and the response function that this needs.
_JSON_ACTIONS = {
    "index": ("List {slug}.", 'json_response({{"items": []}})', "json_response"),
    "store": ("Create one of {slug}.", "created({{}})", "created"),
    "show": ("Show one of {slug}.", "json_response({{}})", "json_response"),
    "update": ("Change one of {slug}.", "json_response({{}})", "json_response"),
    "destroy": ("Delete one of {slug}.", "no_content()", "no_content"),
}


def json_handler(slug: str, actions: Sequence[str]) -> str:
    """The module of a JSON handler with ``actions``."""
    used = sorted({_JSON_ACTIONS[action][2] for action in actions})
    head = _HANDLER_HEAD.format(slug=slug, routes="api")
    imports = f"from karu.web import {', '.join(['Request', 'Response', *used])}\n"
    functions = [
        f'''async def {action}(request: Request) -> Response:
    """{about.format(slug=slug)}"""
    del request
    return {result.format()}
'''
        for action in actions
        for about, result, _ in (_JSON_ACTIONS[action],)
    ]
    return f"{head}{imports}\n\n" + "\n\n".join(functions)


HANDLER_PAGE = (
    _HANDLER_HEAD
    + '''from karu import inertia
from karu.web import Request, Response


async def index(request: Request) -> Response:
    """List {slug}."""
    return await inertia.render("{page}/Index", {{}}, request=request)
'''
)

HANDLER_VIEW = (
    _HANDLER_HEAD
    + '''from karu.view import view
from karu.web import Request, Response


async def index(request: Request) -> Response:
    """List {slug}."""
    del request
    return view("pages/{module}/index", {{}})
'''
)

PAGE = """import {{ Head }} from "@inertiajs/react";

import {{ useI18n }} from "../../hooks/useI18n";

export default function Index() {{
  const {{ _ }} = useI18n();

  return (
    <main>
      <Head title={{_("{title}")}} />
      <h1>{{_("{title}")}}</h1>
    </main>
  );
}}
"""

PAGE_UNTRANSLATED = """import {{ Head }} from "@inertiajs/react";

export default function Index() {{
  return (
    <main>
      <Head title="{title}" />
      <h1>{title}</h1>
    </main>
  );
}}
"""

PAGE_AUTH = """import {{ AppShell }} from "../../components/AppShell";
import {{ useI18n }} from "../../hooks/useI18n";

export default function Index() {{
  const {{ _ }} = useI18n();

  return (
    <AppShell title={{_("{title}")}}>
      <h1>{{_("{title}")}}</h1>
    </AppShell>
  );
}}
"""

PAGE_AUTH_UNTRANSLATED = """import {{ AppShell }} from "../../components/AppShell";

export default function Index() {{
  return (
    <AppShell title="{title}">
      <h1>{title}</h1>
    </AppShell>
  );
}}
"""

VIEW = """{{% extends "layouts/base.html" %}}
{{% block head %}}{{{{ head().title(_("{title}")).render() }}}}{{% endblock %}}
{{% block content %}}
  <h1>{{{{ _("{title}") }}}}</h1>
{{% endblock %}}
"""

VIEW_AUTH = """{{% extends "layouts/app.html" %}}
{{% set here = "{here}" %}}
{{% block head %}}{{{{ head().title(_("{title}")).render() }}}}{{% endblock %}}
{{% block content %}}
  <h1>{{{{ _("{title}") }}}}</h1>
{{% endblock %}}
"""

EVENT = '''"""The {name} event."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class {name}:
    """Say what happened, and carry ids instead of models."""
'''

TEST = '''"""Tests for {name}."""

from __future__ import annotations

from karu.testing import TestClient

from app.bootstrap import create_options


async def test_{snake}() -> None:
    async with TestClient(create_options()) as client:
        response = await client.get("{path}")
        response.assert_ok()
'''

TEST_WITH_CLIENT = '''"""Feature tests for {name}."""

from __future__ import annotations

from karu.testing import TestClient


async def test_{snake}(client: TestClient) -> None:
    response = await client.get("{path}")
    response.assert_ok()
'''

# For a route that needs a sign-in: a guest is refused, and then who it lets in.
TEST_GUARDED = '''"""Feature tests for {name}."""

from __future__ import annotations

{imports}

async def test_{snake}({argument}) -> None:
{body}'''

LISTENER = '''"""The {func} listener, listed with its event in `LISTENERS`."""

from __future__ import annotations

from {event_module} import {event}


async def {func}(event: {event}) -> None:
    """React to the event; hand slow work to a job."""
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

SEEDER = '''"""The `{snake}` database seeder.

Run with ``python main.py db:seed --seeder={snake}``.
"""

from __future__ import annotations

from karu.db import DB
from karu.seed import seeder


async def _run(db: DB) -> None:
    """Insert rows, e.g. ``await UserFactory().count(10).create_many(db=db)``."""
    del db


{name} = seeder("{snake}", _run)
'''

WORKFLOWS_INIT = '''"""Durable workflows. Pass the tuple to `Options(workflows=WORKFLOWS)`.

`python main.py make:workflow <Name>` adds new ones to this tuple, and the first time a migration
for the tables that keep the runs. To sleep, a workflow needs `queue:work` and `QUEUE_DRIVER=redis`,
or `database` with a migration that calls `create_queue_tables(schema)` from `karu.queue`.
"""

from __future__ import annotations

from karu.workflow import Workflow

WORKFLOWS: tuple[type[Workflow], ...] = ()

__all__ = ["WORKFLOWS"]
'''
