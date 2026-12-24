"""Per-instance CacheManager forwarding convenience operations to the default Repository."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from karu._internal.protocols import Clock
from karu.cache.lock import AtomicLock
from karu.cache.memo import MemoRepository
from karu.cache.repository import FactoryFn, Repository
from karu.cache.stores_local import MemoryStore

_logger = logging.getLogger("karu.cache")

__all__ = ["CacheManager"]


class CacheManager:
    """Per-instance registry of named cache repositories with zero global state."""

    def __init__(
        self,
        stores: Mapping[str, Any] | None = None,
        *,
        default: str = "default",
        clock: Clock | None = None,
    ) -> None:
        self._clock = clock
        self._default = default
        self._repos: dict[str, Repository] = {}
        for name, store in (stores or {}).items():
            self.register(name, store)
        if not self._repos:
            self.register(default, MemoryStore(clock=clock))
        if default not in self._repos:
            raise ValueError(
                f"Cache stores must include the default store {default!r}, "
                f"got: {', '.join(map(repr, self._repos))}."
            )

    def register(self, name: str, store: Any, *, default_ttl: float | None = None) -> Repository:
        repo = Repository(store, default_ttl=default_ttl, clock=self._clock)
        self._repos[name] = repo
        return repo

    def stores(self) -> tuple[str, ...]:
        return tuple(self._repos)

    def use(self, name: str | None = None) -> Repository:
        target = self._default if name is None else name
        repo = self._repos.get(target)
        if repo is None:
            raise KeyError(f"Unknown cache store: {target!r}.")
        return repo

    def memo(self, name: str | None = None, *, max_entries: int = 1024) -> MemoRepository:
        return MemoRepository(self.use(name), max_entries=max_entries)

    async def get(self, key: str, default: Any = None) -> Any:
        return await self.use().get(key, default)

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        return await self.use().many(keys)

    async def pull(self, key: str, default: Any = None) -> Any:
        return await self.use().pull(key, default)

    async def has(self, key: str) -> bool:
        return await self.use().has(key)

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self.use().put(key, value, ttl)

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        return await self.use().put_many(values, ttl)

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self.use().add(key, value, ttl)

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        return await self.use().compare_and_swap(key, expected, new_value, ttl)

    async def touch(self, key: str, ttl: float | None) -> bool:
        return await self.use().touch(key, ttl)

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        return await self.use().increment(key, amount)

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        return await self.use().decrement(key, amount)

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        return await self.use().increment_window(key, ttl=ttl)

    async def forget(self, key: str) -> bool:
        return await self.use().forget(key)

    async def flush(self) -> int:
        return await self.use().flush()

    async def prune(self) -> int:
        return await self.use().prune()

    async def remember(self, key: str, ttl: float | None, factory: FactoryFn[Any]) -> Any:
        return await self.use().remember(key, ttl, factory)

    async def remember_forever(self, key: str, factory: FactoryFn[Any]) -> Any:
        return await self.use().remember_forever(key, factory)

    async def flexible(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: FactoryFn[Any]
    ) -> Any:
        return await self.use().flexible(key, fresh_ttl, stale_ttl, factory)

    def lock(self, name: str, seconds: float = 10.0, owner: str | None = None) -> AtomicLock:
        return self.use().lock(name, seconds=seconds, owner=owner)

    def restore_lock(self, name: str, owner: str, seconds: float = 10.0) -> AtomicLock:
        return self.use().restore_lock(name, owner, seconds=seconds)

    async def force_release_lock(self, name: str) -> None:
        await self.use().force_release_lock(name)

    def refresh_pending(self) -> int:
        """Total in-flight ``flexible()`` background refreshes across all stores."""
        return sum(repo.refresh_pending for repo in self._repos.values())

    async def wait_refresh(self, timeout: float | None = None) -> bool:
        """Await in-flight ``flexible()`` background refreshes on every store."""
        results = await asyncio.gather(
            *(repo.wait_refresh(timeout=timeout) for repo in self._repos.values())
        )
        return all(results)

    async def close(self, timeout: float = 5.0) -> None:
        for name, repo in self._repos.items():
            try:
                await repo.close(timeout=timeout)
            except Exception:
                _logger.exception("Error closing cache repository %r.", name)
