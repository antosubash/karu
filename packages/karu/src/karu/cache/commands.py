"""Console commands for clearing and pruning Karu caches."""

from __future__ import annotations

import click

from karu._internal.scope import get_attr_without_masking
from karu.cache.repository import Repository
from karu.console.command import ConsoleContext

__all__ = ["CacheClearCommand", "CachePruneCommand"]


def _selected_store(c: ConsoleContext) -> tuple[str, Repository] | None:
    """Return the store named on the command line (or the default), or report why there is none."""
    cache = get_attr_without_masking(c.app, "cache") if c.app is not None else None
    if cache is None:
        c.error("Cache manager is not configured on this app.")
        return None
    name = c.params["store"]
    if name is not None and name not in cache.stores():
        c.error(f"Unknown cache store: {name!r}. Available: {', '.join(cache.stores())}.")
        return None
    return name or "default", cache.use(name)


class CacheClearCommand:
    """Flush all entries from the default (or named) cache store."""

    name = "cache:clear"
    description = "Flush the application cache."
    params = (click.Argument(["store"], required=False),)

    async def handle(self, c: ConsoleContext) -> int:
        selected = _selected_store(c)
        if selected is None:
            return 1
        label, store = selected
        c.info(f"Cleared {await store.flush()} cache entries from '{label}'.")
        return 0


class CachePruneCommand:
    """Remove expired entries from the default (or named) cache store."""

    name = "cache:prune"
    description = "Prune expired entries from the application cache."
    params = (click.Argument(["store"], required=False),)

    async def handle(self, c: ConsoleContext) -> int:
        selected = _selected_store(c)
        if selected is None:
            return 1
        label, store = selected
        c.info(f"Pruned {await store.prune()} expired entries from '{label}'.")
        return 0
