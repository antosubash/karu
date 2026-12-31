"""Cache manager, stores, locks, and commands for Karu."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu.cache.commands import CacheClearCommand, CachePruneCommand
from karu.cache.file_store import FileStore
from karu.cache.lock import AtomicLock
from karu.cache.manager import CacheManager
from karu.cache.memo import MemoRepository
from karu.cache.repository import CacheEvent, Repository
from karu.cache.store import (
    Envelope,
    EnvelopeStore,
    LockStore,
    LockTimeoutError,
    ManyStore,
    PruningStore,
    Store,
)
from karu.cache.stores_extra import DiscardStore, FailoverStore
from karu.cache.stores_local import MemoryStore

if TYPE_CHECKING:
    from karu.cache.database import DatabaseStore, cache_migration, create_cache_tables

__all__ = [
    "AtomicLock",
    "CacheClearCommand",
    "CacheEvent",
    "CacheManager",
    "CachePruneCommand",
    "DatabaseStore",
    "DiscardStore",
    "Envelope",
    "EnvelopeStore",
    "FailoverStore",
    "FileStore",
    "LockStore",
    "LockTimeoutError",
    "ManyStore",
    "MemoRepository",
    "MemoryStore",
    "PruningStore",
    "Repository",
    "Store",
    "cache_migration",
    "create_cache_tables",
]


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name in ("DatabaseStore", "cache_migration", "create_cache_tables"):
            from karu.cache import database

            return getattr(database, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
