"""High-level cache Repository with remember, single-flight SWR flexible(), and locks."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.json import copy_value, json_value
from karu._internal.protocols import Clock
from karu._internal.scope import create_background_context, current_unit, snapshot_for_finish
from karu.cache.lock import AtomicLock
from karu.cache.store import Envelope, now_ts, pull_from

__all__ = ["FactoryFn", "Repository"]

_MISS: Any = object()
_logger = logging.getLogger("karu.cache")


@dataclass(eq=False, slots=True)
class _Flight:
    """One running computation that other callers wait for."""

    done: asyncio.Future[Any]
    task: asyncio.Task[Any] | None = None


type FactoryFn[T] = Callable[[], Awaitable[T] | T]


async def _invoke_factory(factory: FactoryFn[Any]) -> Any:
    result = factory()
    return await result if inspect.isawaitable(result) else result


def _settle_failure(fut: asyncio.Future[Any], exc: BaseException) -> None:
    """Pass ``exc`` to the callers waiting on ``fut``, or let one take over if we were cancelled.

    A ``CancelledError`` raised inside the factory is a result like any other error.
    """
    if fut.done():
        return
    task = asyncio.current_task()
    if isinstance(exc, asyncio.CancelledError) and task is not None and task.cancelling():
        fut.cancel()
        return
    fut.set_exception(exc)
    fut.exception()  # mark it retrieved: there may be no waiters


class Repository:
    """High-level cache repository with remember, single-flight flexible SWR, and locks."""

    def __init__(
        self,
        store: Any,
        *,
        default_ttl: float | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._default_ttl = default_ttl
        self._clock = clock
        self._inflight: dict[str, _Flight] = {}
        self._refresh_tasks: set[asyncio.Task[Any]] = set()

    @property
    def store(self) -> Any:
        return self._store

    def _ttl(self, ttl: float | None) -> float | None:
        return self._default_ttl if ttl is None else ttl

    async def get(self, key: str, default: Any = None) -> Any:
        value = await self._store.get(key, _MISS)
        return default if value is _MISS else value

    async def many(self, keys: list[str] | tuple[str, ...]) -> dict[str, Any]:
        result: dict[str, Any] = await self._store.many(list(keys))
        return result

    async def pull(self, key: str, default: Any = None) -> Any:
        return await pull_from(self._store, key, default)

    async def has(self, key: str) -> bool:
        return await self.get(key, _MISS) is not _MISS

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return bool(await self._store.put(key, value, self._ttl(ttl)))

    async def put_many(self, values: dict[str, Any], ttl: float | None = None) -> bool:
        return bool(await self._store.put_many(values, self._ttl(ttl)))

    async def add(self, key: str, value: Any, ttl: float | None = None) -> bool:
        return bool(await self._store.add(key, value, self._ttl(ttl)))

    async def compare_and_swap(
        self, key: str, expected: Any, new_value: Any, ttl: float | None = None
    ) -> bool:
        return bool(await self._store.compare_and_swap(key, expected, new_value, self._ttl(ttl)))

    async def touch(self, key: str, ttl: float | None) -> bool:
        return bool(await self._store.touch(key, ttl))

    async def increment(self, key: str, amount: int | float = 1) -> int | float:
        result: int | float = await self._store.increment(key, amount)
        return result

    async def decrement(self, key: str, amount: int | float = 1) -> int | float:
        result: int | float = await self._store.decrement(key, amount)
        return result

    async def increment_window(self, key: str, *, ttl: float) -> tuple[int, float]:
        """Atomically bump a fixed-window counter (see ``WindowStore``)."""
        fn = getattr(self._store, "increment_window", None)
        if fn is None:
            raise NotImplementedError(
                f"{type(self._store).__name__} does not support increment_window."
            )
        result: tuple[int, float] = await fn(key, ttl=ttl)
        return result

    async def forget(self, key: str) -> bool:
        return bool(await self._store.forget(key))

    async def flush(self) -> int:
        return int(await self._store.flush())

    async def prune(self) -> int:
        prune_fn = getattr(self._store, "prune", None)
        return 0 if prune_fn is None else int(await prune_fn())

    async def remember(self, key: str, ttl: float | None, factory: FactoryFn[Any]) -> Any:
        """Return the cached value, else call ``factory``, cache its result and return it.

        The result is always the JSON form, so the first call returns what later calls will.
        """
        return await self._remember(key, self._ttl(ttl), factory)

    async def remember_forever(self, key: str, factory: FactoryFn[Any]) -> Any:
        return await self._remember(key, None, factory)

    async def _remember(self, key: str, ttl: float | None, factory: FactoryFn[Any]) -> Any:
        existing = await self.get(key, _MISS)
        if existing is not _MISS:
            return existing
        value = json_value(await _invoke_factory(factory))
        await self._store.put(key, value, ttl)
        return value

    async def _read_envelope(self, key: str) -> Envelope | None:
        get_env = getattr(self._store, "get_envelope", None)
        if callable(get_env):
            env: Envelope | None = await get_env(key)
            return env
        value = await self._store.get(key, _MISS)
        return None if value is _MISS else Envelope(value=value)

    async def _write_flexible(
        self, key: str, value: Any, fresh_ttl: float, stale_ttl: float
    ) -> None:
        now = now_ts(self._clock)
        fresh = max(0.0, float(fresh_ttl))
        stale = max(0.0, float(stale_ttl))
        env = Envelope(value=value, expires_at=now + fresh, stale_at=now + fresh + stale)
        put_env = getattr(self._store, "put_envelope", None)
        if callable(put_env):
            await put_env(key, env, fresh + stale)
        else:
            await self._store.put(key, value, fresh + stale)

    async def _compute_single_flight(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: FactoryFn[Any]
    ) -> Any:
        while (existing := self._inflight.get(key)) is not None:
            if existing.task is asyncio.current_task():
                raise RuntimeError(f"The flexible() factory for {key!r} waits for its own value.")
            # wait() leaves the shared future alone when this caller is cancelled. A cancelled
            # future means the computing caller went away, so one of the waiters takes over.
            await asyncio.wait({existing.done})
            if not existing.done.cancelled():
                return copy_value(existing.done.result())
            if self._inflight.get(key) is existing:
                del self._inflight[key]  # its owner is still cleaning up
        flight = self._start_flight(key)
        return await self._land_flight(flight, key, fresh_ttl, stale_ttl, factory)

    def _start_flight(self, key: str) -> _Flight:
        flight = self._inflight[key] = _Flight(asyncio.get_running_loop().create_future())
        return flight

    async def _land_flight(
        self,
        flight: _Flight,
        key: str,
        fresh_ttl: float,
        stale_ttl: float,
        factory: FactoryFn[Any],
    ) -> Any:
        """Compute and store the value, and settle ``flight`` for the callers waiting on it."""
        flight.task = asyncio.current_task()
        try:
            value = json_value(await _invoke_factory(factory))
            await self._write_flexible(key, value, fresh_ttl, stale_ttl)
        except BaseException as exc:
            _settle_failure(flight.done, exc)
            raise
        else:
            if not flight.done.done():
                flight.done.set_result(copy_value(value))
            return value
        finally:
            if self._inflight.get(key) is flight:
                del self._inflight[key]

    def _schedule_refresh(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: FactoryFn[Any]
    ) -> None:
        if key in self._inflight:
            return
        # Register the flight synchronously before create_task so concurrent
        # stale reads coalesce onto a single background refresh.
        flight = self._start_flight(key)

        async def _refresh() -> None:
            try:
                await self._land_flight(flight, key, fresh_ttl, stale_ttl, factory)
            except Exception:
                _logger.exception("Background cache refresh failed for key %r.", key)
            finally:
                bg_unit = current_unit()
                if bg_unit is not None and bg_unit.finisher is not None:
                    from karu.web.asgi import resolve_reporter

                    await bg_unit.finisher.close(resolve_reporter(bg_unit.app))

        unit = current_unit()
        bg_ctx = create_background_context(unit) if unit is not None else snapshot_for_finish()
        task = asyncio.create_task(_refresh(), context=bg_ctx)
        self._refresh_tasks.add(task)
        task.add_done_callback(self._refresh_tasks.discard)

    async def flexible(
        self, key: str, fresh_ttl: float, stale_ttl: float, factory: FactoryFn[Any]
    ) -> Any:
        """Serve fresh entries, SWR-refresh stale entries, and coalesce misses."""
        env = await self._read_envelope(key)
        now = now_ts(self._clock)
        if env is not None and not env.is_expired(now):
            if env.is_stale(now):
                self._schedule_refresh(key, fresh_ttl, stale_ttl, factory)
            return env.value
        return await self._compute_single_flight(key, fresh_ttl, stale_ttl, factory)

    def lock(self, name: str, seconds: float = 10.0, owner: str | None = None) -> AtomicLock:
        return AtomicLock(self._store, name, seconds=seconds, owner=owner)

    def restore_lock(self, name: str, owner: str, seconds: float = 10.0) -> AtomicLock:
        return AtomicLock(self._store, name, seconds=seconds, owner=owner)

    async def force_release_lock(self, name: str) -> None:
        await self._store.force_release_lock(name)

    @property
    def refresh_pending(self) -> int:
        """Number of in-flight ``flexible()`` background refreshes."""
        return len(self._refresh_tasks)

    async def wait_refresh(self, timeout: float | None = None) -> bool:
        """Await in-flight ``flexible()`` background refreshes (True if all finished)."""
        if not self._refresh_tasks:
            return True
        _done, pending = await asyncio.wait(set(self._refresh_tasks), timeout=timeout)
        return not pending

    async def close(self, timeout: float = 5.0) -> None:
        if not self._refresh_tasks:
            return
        tasks = set(self._refresh_tasks)
        try:
            _done, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                _logger.warning(
                    "Timed out waiting for %d cache refresh task(s); cancelling.", len(pending)
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            self._refresh_tasks.clear()
