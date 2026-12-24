"""Migrator and seeder factories mixed into App."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu._internal.clock import AppClockProxy

if TYPE_CHECKING:
    from karu.migrate.migration import Migrator
    from karu.seed.seeder import SeedRunner


class ToolsAppMixin:
    """Lazy ``migrator()`` / ``seeder()`` factories for the CLI and tests."""

    migrations: tuple[Any, ...]
    seeders: tuple[Any, ...]
    options: Any
    events: Any

    if TYPE_CHECKING:

        @property
        def db(self) -> Any: ...

    def migrator(self) -> Migrator:
        from karu.migrate.migration import Migrator

        clock = AppClockProxy(self)
        return Migrator(self.db, self.migrations, schema_dump=self.options.schema_dump, clock=clock)

    def seeder(self, *, mute_events: bool = False) -> SeedRunner:
        from karu.seed.seeder import SeedRunner

        return SeedRunner(
            self.db, self.seeders, mute_events=mute_events, events=self.events, app=self
        )
