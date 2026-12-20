"""Bounded per-UnitScope LRU memoization layer over a cache Repository."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.scope import current_unit

__all__ = ["MemoRepository"]

_MISS: Any = object()
type _FactoryFn[T] = Callable[[], Awaitable[T] | T]


class MemoRepository:
    """Bounded per-UnitScope LRU memoization layer over a Repository."""

    def __init__(self, repo: Any, *, max_entries: int = 1024) -> None:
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
        cache[key] = value
        while len(cache) > self._max_entries:
            cache.popitem(last=False)

    def _drop_local(self, key: str) -> None:
        cache = self._lru()
        if cache is not None:
            cache.pop(key, None)

    async def get(self, key: str, default: Any = None) -> Any:
        cache = self._lru()
        if cache is not None and key in cache:
            cache.move_to_end(key)
            val = cache[key]
            return default if val is _MISS else val
        val = await self._repo.get(key, _MISS)
        self._set_local(key, val)
        return default if val is _MISS else val

    async def has(self, key: str) -> bool:
        cache = self._lru()
        if cache is not None and key in cache:
            cache.move_to_end(key)
            return cache[key] is not _MISS
        val = await self._repo.get(key, _MISS)
        self._set_local(key, val)
        return val is not _MISS

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        cache = self._lru()
        key_list = list(keys)
        result: dict[str, Any] = {}
        missing: list[str] = []
        for key in key_list:
            if cache is not None and key in cache:
                cache.move_to_end(key)
                val = cache[key]
                result[key] = None if val is _MISS else val
            else:
                missing.append(key)
        if missing:
            fetched: dict[str, Any] = await self._repo.many(missing)
            for key in missing:
                val = fetched.get(key)
                result[key] = val
                # Do not cache None as _MISS: Store.many() collapses absent keys and None.
                if val is not None:
                    self._set_local(key, val)
        return {key: result[key] for key in key_list}

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        ok = bool(await self._repo.put(key, value, ttl))
        if ok:
            self._set_local(key, value)
        return ok

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        ok = bool(await self._repo.put_many(values, ttl))
        if ok:
            for k, v in values.items():
                self._set_local(k, v)
        return ok

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        ok = bool(await self._repo.add(key, value, ttl))
        if ok:
            self._set_local(key, value)
        else:
            self._drop_local(key)
        return ok

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        ok = bool(await self._repo.compare_and_swap(key, expected, new_value, ttl))
        if ok:
            self._set_local(key, new_value)
        else:
            self._drop_local(key)
        return ok

    async def touch(self, key: str, ttl: float | None) -> bool:
        ok = bool(await self._repo.touch(key, ttl))
        if not ok:
            self._drop_local(key)
        return ok

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        val: int | float = await self._repo.increment(key, amount)
        self._set_local(key, val)
        return val

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        val: int | float = await self._repo.decrement(key, amount)
        self._set_local(key, val)
        return val

    async def pull(self, key: str, default: Any = None) -> Any:
        val = await self._repo.pull(key, default)
        self._drop_local(key)
        return val

    async def forget(self, key: str) -> bool:
        ok = bool(await self._repo.forget(key))
        self._drop_local(key)
        return ok

    async def flush(self) -> int:
        cache = self._lru()
        if cache is not None:
            cache.clear()
        return int(await self._repo.flush())

    async def prune(self) -> int:
        count = int(await self._repo.prune())
        cache = self._lru()
        if cache is not None:
            cache.clear()
        return count

    def lock(self, name: str, seconds: float = 10.0, owner: str | None = None) -> Any:
        return self._repo.lock(name, seconds=seconds, owner=owner)

    def restore_lock(self, name: str, owner: str, seconds: float = 10.0) -> Any:
        return self._repo.restore_lock(name, owner, seconds=seconds)

    async def force_release_lock(self, name: str) -> None:
        await self._repo.force_release_lock(name)

    async def remember(self, key: str, ttl: float | None, factory: _FactoryFn[Any]) -> Any:
        cache = self._lru()
        if cache is not None and key in cache and cache[key] is not _MISS:
            cache.move_to_end(key)
            return cache[key]
        val = await self._repo.remember(key, ttl, factory)
        self._set_local(key, val)
        return val

    async def remember_forever(self, key: str, factory: _FactoryFn[Any]) -> Any:
        return await self.remember(key, None, factory)

    async def flexible(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: _FactoryFn[Any]
    ) -> Any:
        cache = self._lru()
        if cache is not None and key in cache and cache[key] is not _MISS:
            cache.move_to_end(key)
            return cache[key]
        val = await self._repo.flexible(key, fresh_ttl, stale_ttl, factory)
        self._set_local(key, val)
        return val
