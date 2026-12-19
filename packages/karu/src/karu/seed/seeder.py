"""Seeder protocol, function wrapper, and sequential SeedRunner."""

from __future__ import annotations

import contextlib
import inspect
import sys
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable

from karu._internal.scope import current_unit
from karu.db.connection import DB

__all__ = ["FunctionSeeder", "SeedRunner", "Seeder", "seeder"]


@runtime_checkable
class Seeder(Protocol):
    """Contract implemented by Karu database seeders."""

    name: str

    async def run(self, db: DB) -> None: ...


class FunctionSeeder:
    """Adapter wrapping a sync or async callable(db) as a Seeder."""

    def __init__(self, name: str, fn: Callable[[DB], Awaitable[Any] | Any]) -> None:
        if not name or not isinstance(name, str):
            raise ValueError("Seeder name must be a non-empty string.")
        self.name = name
        self._fn = fn

    async def run(self, db: DB) -> None:
        result = self._fn(db)
        if inspect.isawaitable(result):
            await result


def seeder(name: str, fn: Callable[[DB], Awaitable[Any] | Any]) -> FunctionSeeder:
    """Create a FunctionSeeder from a name and callable(db)."""
    return FunctionSeeder(name=name, fn=fn)


class SeedRunner:
    """Executes registered seeders sequentially with optional event muting."""

    def __init__(
        self,
        db: DB,
        seeders: Sequence[Seeder],
        *,
        mute_events: bool = False,
        events: Any = None,
        app: Any = None,
    ) -> None:
        self._db = db
        self._seeders: tuple[Seeder, ...] = tuple(seeders)
        self._mute_events = mute_events
        self._events = events
        self._app = app

    async def run(self, *, only: str | None = None) -> list[str]:
        """Run all registered seeders (or only the named one) and return names executed."""
        selected = self._seeders
        if only is not None:
            selected = tuple(s for s in self._seeders if s.name == only)
            if not selected:
                raise KeyError(f"Seeder {only!r} is not registered.")

        ran: list[str] = []
        async with contextlib.AsyncExitStack() as astack:
            if (
                self._app is not None
                and current_unit() is None
                and callable(getattr(self._app, "scope", None))
            ):
                await astack.enter_async_context(self._app.scope())
            with contextlib.ExitStack() as stack:
                if self._mute_events:
                    if self._events is not None and callable(getattr(self._events, "muted", None)):
                        stack.enter_context(self._events.muted())
                    model_mod = sys.modules.get("karu.model")
                    model_muted = (
                        getattr(model_mod, "muted", None) if model_mod is not None else None
                    )
                    if callable(model_muted):
                        stack.enter_context(model_muted())
                for item in selected:
                    await item.run(self._db)
                    ran.append(item.name)
        return ran
