"""Console commands for clearing and pruning Karu caches."""

from __future__ import annotations

from karu._internal.scope import get_attr_without_masking
from karu.console.command import ConsoleContext

__all__ = ["CacheClearCommand", "CachePruneCommand"]


class CacheClearCommand:
    """Flush all entries from the default (or named) cache store."""

    name = "cache:clear"
    description = "Flush the application cache."
    usage = "cache:clear [store]"

    async def handle(self, c: ConsoleContext) -> int:
        cache = get_attr_without_masking(c.app, "cache") if c.app is not None else None
        if cache is None:
            c.error("Cache manager is not configured on this app.")
            return 1
        store_name = c.args[0] if c.args else None
        count = await cache.use(store_name).flush()
        label = store_name or "default"
        c.info(f"Cleared {count} cache entries from '{label}'.")
        return 0


class CachePruneCommand:
    """Remove expired entries from the default (or named) cache store."""

    name = "cache:prune"
    description = "Prune expired entries from the application cache."
    usage = "cache:prune [store]"

    async def handle(self, c: ConsoleContext) -> int:
        cache = get_attr_without_masking(c.app, "cache") if c.app is not None else None
        if cache is None:
            c.error("Cache manager is not configured on this app.")
            return 1
        store_name = c.args[0] if c.args else None
        count = await cache.use(store_name).prune()
        label = store_name or "default"
        c.info(f"Pruned {count} expired entries from '{label}'.")
        return 0
