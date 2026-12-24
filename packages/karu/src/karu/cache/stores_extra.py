"""Fallback and no-op cache stores: FailoverStore and DiscardStore."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from karu.cache.store import Envelope, advance_window, now_ts, pull_from
from karu.cache.stores_local import MemoryStore

__all__ = ["DiscardStore", "FailoverStore"]

_logger = logging.getLogger("karu.cache")


def _operational_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [OSError, TimeoutError]
    try:
        from karu.db.errors import DBError

        errors.append(DBError)
    except ImportError:
        pass
    try:
        from redis.exceptions import RedisError

        errors.append(RedisError)
    except ImportError:
        pass
    return tuple(errors)


class FailoverStore:
    """Cache store that falls back to a secondary store on operational errors.

    Nothing is copied between the two stores. A key that is changed or forgotten during an outage
    has its old value again when the primary comes back, until that value expires, so use short
    TTLs for anything that must not be stale.

    Locks stay on the primary and raise while it is down. With ``failover_locks=True`` they move
    to the fallback, which doesn't know who holds a lock on the primary, so two owners can hold
    the same lock.
    """

    def __init__(self, primary: Any, fallback: Any, *, failover_locks: bool = False) -> None:
        self._primary = primary
        self._fallback = fallback
        self._failover_locks = failover_locks
        self._errors = _operational_errors()

    async def _attempt(self, name: str, op: Callable[[Any], Awaitable[Any]]) -> Any:
        try:
            return await op(self._primary)
        except self._errors as exc:
            _logger.warning("Cache primary %s failed (%s); using fallback.", name, exc)
            return await op(self._fallback)

    async def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        return await self._attempt(name, lambda store: getattr(store, name)(*args, **kwargs))

    async def _call_lock(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self._failover_locks:
            return await self._call(name, *args, **kwargs)
        fn: Callable[..., Awaitable[Any]] = getattr(self._primary, name)
        return await fn(*args, **kwargs)

    async def get_envelope(self, key: str) -> Envelope | None:
        result: Envelope | None = await self._call("get_envelope", key)
        return result

    async def get(self, key: str, default: Any = None) -> Any:
        return await self._call("get", key, default)

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        result: dict[str, Any] = await self._call("many", keys)
        return result

    async def pull(self, key: str, default: Any = None) -> Any:
        return await self._attempt("pull", lambda store: pull_from(store, key, default))

    async def put_envelope(self, key: str, envelope: Envelope) -> bool:
        return bool(await self._call("put_envelope", key, envelope))

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return bool(await self._call("put", key, value, ttl))

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        return bool(await self._call("put_many", values, ttl))

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return bool(await self._call("add", key, value, ttl))

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        return bool(await self._call("compare_and_swap", key, expected, new_value, ttl))

    async def touch(self, key: str, ttl: float | None) -> bool:
        return bool(await self._call("touch", key, ttl))

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        result: int | float = await self._call("increment", key, amount)
        return result

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        result: int | float = await self._call("decrement", key, amount)
        return result

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        result: tuple[int, float] = await self._call("increment_window", key, ttl=ttl)
        return result

    async def forget(self, key: str) -> bool:
        return bool(await self._call("forget", key))

    async def flush(self) -> int:
        return int(await self._call("flush"))

    async def prune(self) -> int:
        return int(await self._call("prune"))

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        return bool(await self._call_lock("acquire_lock", name, owner, ttl_seconds))

    async def release_lock(self, name: str, owner: str) -> bool:
        return bool(await self._call_lock("release_lock", name, owner))

    async def force_release_lock(self, name: str) -> None:
        await self._call_lock("force_release_lock", name)


class DiscardStore:
    """No-op cache store that drops all writes and always misses reads."""

    async def get_envelope(self, key: str) -> Envelope | None:
        return None

    async def get(self, key: str, default: Any = None) -> Any:
        return default

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        return dict.fromkeys(keys)

    async def pull(self, key: str, default: Any = None) -> Any:
        return default

    async def put_envelope(self, key: str, envelope: Envelope) -> bool:
        return True

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return True

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        return True

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return True

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        return False

    async def touch(self, key: str, ttl: float | None) -> bool:
        return False

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        return amount

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        return -amount

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        return advance_window(None, now_ts(None), ttl)

    async def forget(self, key: str) -> bool:
        return True

    async def flush(self) -> int:
        return 0

    async def prune(self) -> int:
        return 0

    async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        return True

    async def release_lock(self, name: str, owner: str) -> bool:
        return True

    async def force_release_lock(self, name: str) -> None:
        return None


def has_local_locks(cache: Any) -> bool:
    """Whether another process can hold the same lock of ``cache`` (a ``CacheManager``)."""
    return isinstance(cache.use().store, (MemoryStore, DiscardStore))
