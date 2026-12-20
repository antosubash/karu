"""Cache manager, stores, locks, and commands for Karu."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu.cache.commands import CacheClearCommand, CachePruneCommand
from karu.cache.lock import AtomicLock
from karu.cache.manager import CacheManager, MemoRepository, Repository
from karu.cache.store import (
    Envelope,
    EnvelopeStore,
    LockStore,
    LockTimeoutError,
    ManyStore,
    PruningStore,
    Store,
)
from karu.cache.stores_local import DiscardStore, FailoverStore, FileStore, MemoryStore

if TYPE_CHECKING:
    from karu.cache.database import DatabaseStore, create_cache_tables

__all__ = [
    "AtomicLock",
    "CacheClearCommand",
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
    "create_cache_tables",
]


def __getattr__(name: str) -> Any:
    if name in ("DatabaseStore", "create_cache_tables"):
        from karu.cache import database

        return getattr(database, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
