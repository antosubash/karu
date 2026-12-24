"""Bounded per-UnitScope LRU memoization layer over a cache Repository."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.json import copy_value
from karu._internal.scope import current_unit
from karu.cache.lock import AtomicLock
from karu.cache.repository import FactoryFn, Repository

__all__ = ["MemoRepository"]

_MISS: Any = object()


class MemoRepository:
    """Bounded per-UnitScope LRU memoization layer over a Repository.

    Reads are kept for the rest of the unit of work. A write goes to the repository and drops the
    kept value, so the next read sees what the store holds.
    """

    def __init__(self, repo: Repository, *, max_entries: int = 1024) -> None:
        self._repo = repo
        self._max_entries = max(1, int(max_entries))
        self._extra_key = f"_karu_cache_memo:{id(repo)}"

    def _lru(self) -> OrderedDict[str, Any] | None:
        unit = current_unit()
        if unit is None:
            return None
        cache = unit.get_extra(self._extra_key)
        if cache is None:
            cache = OrderedDict()
            unit.set_extra(self._extra_key, cache)
        return cache

    def _set_local(self, key: str, value: Any) -> None:
        cache = self._lru()
        if cache is None:
            return
        if key in cache:
            cache.move_to_end(key)
        cache[key] = value if value is _MISS else copy_value(value)
        while len(cache) > self._max_entries:
            cache.popitem(last=False)

    def _drop_local(self, *keys: str) -> None:
        cache = self._lru()
        if cache is not None:
            for key in keys:
                cache.pop(key, None)

    def _get_local(self, key: str) -> tuple[bool, Any]:
        """Return ``(found, value)``; the value is a copy, or ``_MISS`` for a known miss."""
        cache = self._lru()
        if cache is None or key not in cache:
            return False, None
        cache.move_to_end(key)
        val = cache[key]
        return True, val if val is _MISS else copy_value(val)

    async def _write[T](self, op: Awaitable[T], *keys: str) -> T:
        try:
            return await op
        finally:
            self._drop_local(*keys)

    async def _read(self, key: str) -> Any:
        found, val = self._get_local(key)
        if not found:
            val = await self._repo.get(key, _MISS)
            self._set_local(key, val)
        return val

    async def get(self, key: str, default: Any = None) -> Any:
        val = await self._read(key)
        return default if val is _MISS else val

    async def has(self, key: str) -> bool:
        return await self._read(key) is not _MISS

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        result: dict[str, Any] = dict.fromkeys(keys)
        missing: list[str] = []
        for key in result:
            found, val = self._get_local(key)
            if not found:
                missing.append(key)
            elif val is not _MISS:
                result[key] = val
        if missing:
            for key, val in (await self._repo.many(missing)).items():
                result[key] = val
                # None may mean an absent key or a stored None, so it can't be kept.
                if val is not None:
                    self._set_local(key, val)
        return result

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self._write(self._repo.put(key, value, ttl), key)

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        return await self._write(self._repo.put_many(values, ttl), *values)

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return await self._write(self._repo.add(key, value, ttl), key)

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        return await self._write(self._repo.compare_and_swap(key, expected, new_value, ttl), key)

    async def touch(self, key: str, ttl: float | None) -> bool:
        return await self._write(self._repo.touch(key, ttl), key)

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        return await self._write(self._repo.increment(key, amount), key)

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        return await self._write(self._repo.decrement(key, amount), key)

    async def pull(self, key: str, default: Any = None) -> Any:
        return await self._write(self._repo.pull(key, default), key)

    async def forget(self, key: str) -> bool:
        return await self._write(self._repo.forget(key), key)

    async def flush(self) -> int:
        return await self._write(self._repo.flush(), *(self._lru() or ()))

    async def prune(self) -> int:
        return await self._write(self._repo.prune(), *(self._lru() or ()))

    def lock(self, name: str, seconds: float = 10.0, owner: str | None = None) -> AtomicLock:
        return self._repo.lock(name, seconds=seconds, owner=owner)

    def restore_lock(self, name: str, owner: str, seconds: float = 10.0) -> AtomicLock:
        return self._repo.restore_lock(name, owner, seconds=seconds)

    async def force_release_lock(self, name: str) -> None:
        await self._repo.force_release_lock(name)

    async def _computed(self, key: str, compute: Callable[[], Awaitable[Any]]) -> Any:
        found, val = self._get_local(key)
        if found and val is not _MISS:
            return val
        val = await compute()
        self._set_local(key, val)
        return val

    async def remember(self, key: str, ttl: float | None, factory: FactoryFn[Any]) -> Any:
        return await self._computed(key, lambda: self._repo.remember(key, ttl, factory))

    async def remember_forever(self, key: str, factory: FactoryFn[Any]) -> Any:
        return await self._computed(key, lambda: self._repo.remember_forever(key, factory))

    async def flexible(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: FactoryFn[Any]
    ) -> Any:
        return await self._computed(
            key, lambda: self._repo.flexible(key, fresh_ttl, stale_ttl, factory)
        )
