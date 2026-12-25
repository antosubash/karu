# One complete package

`karu-announcements` shows short messages on every page of an app. It has a table, a route, a command, a setting and an option.

`pyproject.toml`

```toml
[project]
name = "karu-announcements"
version = "0.1.0"
description = "Short announcements for Karu apps"
readme = "README.md"
requires-python = ">=3.12"
dependencies = ["karu[db]>=0.0.1"]

[dependency-groups]
dev = ["karu[sqlite,testing]", "pytest>=8", "pytest-asyncio>=0.24", "ruff>=0.8", "ty>=0.0.29"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/karu_announcements"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
testpaths = ["tests"]
pythonpath = ["src"]

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.ruff.lint]
select = ["E", "W", "F", "I", "B", "UP", "S", "SIM", "RUF", "ANN", "ASYNC", "N"]

[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = ["S101"]
```

`src/karu_announcements/__init__.py`

```python
"""Short announcements for Karu apps."""

from karu_announcements.models import Announcement
from karu_announcements.package import AnnouncementsPackage

__all__ = ["Announcement", "AnnouncementsPackage"]
```

`src/karu_announcements/package.py`

```python
"""What the package adds to an app."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from karu import Registrar
from karu.web import Request

from karu_announcements import routes
from karu_announcements.commands import PublishAnnouncement
from karu_announcements.migrations import MIGRATIONS
from karu_announcements.settings import Settings


def _nobody(request: Request) -> bool:
    del request
    return False


@dataclass(frozen=True, slots=True)
class AnnouncementsPackage:
    """Add with ``Options(packages=(AnnouncementsPackage(can_read=...),))``."""

    can_read: Callable[[Request], bool] = _nobody

    def register(self, r: Registrar) -> None:
        limit = r.env.int_("ANNOUNCEMENTS_LIMIT", 5)
        r.services(Settings(limit=limit, can_read=self.can_read))
        r.migrations(*MIGRATIONS)
        r.commands(PublishAnnouncement())
        r.api(routes.register)
```

`src/karu_announcements/settings.py`

```python
"""What the handlers need, read once at startup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from karu.web import Request


@dataclass(frozen=True, slots=True)
class Settings:
    """Read it in a handler with ``services_of(Settings)``."""

    limit: int
    can_read: Callable[[Request], bool]
```

`src/karu_announcements/models.py`

```python
"""The tables of the package. Its Base is its own, so that it works beside any app's models."""

from __future__ import annotations

from karu import orm
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(orm.Model, DeclarativeBase):
    """The base class of the package's models."""


class Announcement(orm.Timestamps, Base):
    """A short message for everyone."""

    __tablename__ = "announcements"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    message: Mapped[str]
```

`src/karu_announcements/migrations.py`

```python
"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define(t: Blueprint) -> None:
    t.id()
    t.string("message", 500)
    t.timestamps_tz()


async def _create(schema: Schema) -> None:
    await schema.create("announcements", _define)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="announcements_0001_create_announcements", up=_create),
)
```

`src/karu_announcements/routes.py`

```python
"""The package's routes. The app decides who may use them, with an option."""

from __future__ import annotations

from karu.routing import Router

from karu_announcements import handlers


def register(router: Router) -> None:
    """Register the JSON routes, which the app mounts under /api."""
    router.get("/announcements", handlers.index).name("announcements.index")
```

`src/karu_announcements/handlers.py`

```python
"""The announcements resource."""

from __future__ import annotations

from karu import db, services_of
from karu.web import Request, Response, abort, json_response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from karu_announcements.models import Announcement
from karu_announcements.settings import Settings


class AnnouncementItem(BaseModel):
    """What a reader gets to see."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    message: str


async def index(request: Request) -> Response:
    """List the newest announcements."""
    settings = services_of(Settings)
    if not settings.can_read(request):
        abort(403)
    query = select(Announcement).order_by(Announcement.id.desc()).limit(settings.limit)
    async with db.session(read_only=True) as session:
        found = (await session.scalars(query)).all()
    return json_response({"items": [AnnouncementItem.model_validate(item) for item in found]})
```

`src/karu_announcements/commands.py`

```python
"""The package's console commands."""

from __future__ import annotations

import click
from karu import db
from karu.console import ConsoleContext

from karu_announcements.models import Announcement


class PublishAnnouncement:
    """Publish a message."""

    name = "announcements:publish"
    description = "Publish an announcement."
    params = (click.Argument(["message"]),)

    async def handle(self, c: ConsoleContext) -> int:
        async with db.session() as session:
            session.add(Announcement(message=c.params["message"]))
        c.info("Published.")
        return 0
```

`tests/test_package.py`

```python
"""The package's shape, and what it does in a small app."""

from __future__ import annotations

from karu import Options
from karu.config import read_testing_env
from karu.testing import TestClient
from karu.testing.contracts import contract_package

from karu_announcements import AnnouncementsPackage


async def test_the_package_follows_the_standard() -> None:
    await contract_package(AnnouncementsPackage())


async def test_readers_get_the_newest_announcements() -> None:
    env = read_testing_env({"ANNOUNCEMENTS_LIMIT": "1"})
    package = AnnouncementsPackage(can_read=lambda request: True)
    options = Options(env=env, packages=(package,))
    async with TestClient(options) as client, client.refresh_database():
        await client.command().run("announcements:publish", "First")
        await client.command().run("announcements:publish", "Second")
        shown = await client.get("/api/announcements")
        shown.assert_json_path("items.0.message", "Second").assert_json_count(1, "items")


async def test_nobody_may_read_unless_the_app_says_so() -> None:
    options = Options(env=read_testing_env(), packages=(AnnouncementsPackage(),))
    async with TestClient(options) as client:
        (await client.get("/api/announcements")).assert_forbidden()
```
