"""Multi-layer per-app caching for menus, headers, and footers (zero global state)."""

from __future__ import annotations

import asyncio
import copy
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from karu import dates, require_app, services_of

from karu_pages.caching import bump_page_cache_generation
from karu_pages.settings import Settings

_CHROME_GEN_KEY = "karu_pages:chrome_gen"
_DEFAULT_MAX_ENTRIES = 256


class ChromeCache:
    """Per-``App`` bounded in-process L1 cache + per-key single-flight lock for site chrome.

    Registered via ``r.services(ChromeCache())`` so parallel ``App`` instances stay completely
    isolated with zero module-level state.
    """

    __slots__ = ("_entries", "_gen", "_locks", "_max_entries")

    def __init__(self, *, max_entries: int = _DEFAULT_MAX_ENTRIES) -> None:
        self._max_entries = max(16, max_entries)
        self._gen: int | None = None
        self._entries: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()
        self._locks: dict[tuple[Any, ...], list[Any]] = {}

    def observe_generation(self, gen: int) -> None:
        """Drop stale L1 entries whenever the shared generation changes (or after cache flush)."""
        if self._gen != gen:
            self._entries.clear()
            self._gen = gen

    def get(self, key: tuple[Any, ...]) -> tuple[bool, Any]:
        """Return ``(hit, value)`` from L1 if present and unexpired on the active ``Clock``."""
        found = self._entries.get(key)
        if found is None:
            return False, None
        expires_at, value = found
        if dates.now().timestamp() >= expires_at:
            self._entries.pop(key, None)
            return False, None
        self._entries.move_to_end(key)
        return True, _clone_cached(value)

    def put(self, key: tuple[Any, ...], value: Any, *, ttl: int) -> None:  # noqa: ANN401
        """Store ``value`` in L1 with clock-aware TTL and LRU eviction."""
        if ttl <= 0:
            return
        expires_at = dates.now().timestamp() + float(ttl)
        self._entries[key] = (expires_at, _clone_cached(value))
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        """Drop all L1 entries immediately (called on local mutations)."""
        self._entries.clear()
        self._gen = None

    def acquire_lock_ref(self, key: tuple[Any, ...]) -> asyncio.Lock:
        """Return a refcounted per-key lock to coalesce concurrent misses in the same process."""
        entry = self._locks.get(key)
        if entry is None:
            lock = asyncio.Lock()
            self._locks[key] = [lock, 1]
            return lock
        entry[1] += 1
        return entry[0]

    def release_lock_ref(self, key: tuple[Any, ...], lock: asyncio.Lock) -> None:
        """Decrement lock refcount and prune the entry once no waiter holds a reference."""
        entry = self._locks.get(key)
        if entry is not None and entry[0] is lock:
            entry[1] -= 1
            if entry[1] <= 0:
                self._locks.pop(key, None)


def _clone_cached(value: Any) -> Any:  # noqa: ANN401
    if value is None or isinstance(value, (str, bytes, int, float, bool)):
        return value
    return copy.deepcopy(value)


def effective_chrome_ttl() -> int:
    """Return the active chrome cache TTL in seconds (``0`` disables caching)."""
    return services_of(Settings).effective_chrome_cache_ttl


async def current_chrome_generation() -> int:
    """Return the shared invalidation generation for menus, headers, and footers.

    Seeds a fresh random integer on cold start or after ``cache:clear`` so L1 entries from
    before a cache flush can never be reused.
    """
    cache = require_app("karu_pages").cache
    raw = await cache.get(_CHROME_GEN_KEY)
    if isinstance(raw, int) and raw > 0:
        return raw
    seed = secrets.randbits(40) + 1
    await cache.add(_CHROME_GEN_KEY, seed)
    seeded = await cache.get(_CHROME_GEN_KEY)
    return int(seeded) if isinstance(seeded, int) and seeded > 0 else seed


async def bump_chrome_cache_generation() -> None:
    """Atomically invalidate cached menus, headers, footers, and full public pages."""
    cache = require_app("karu_pages").cache
    raw = await cache.get(_CHROME_GEN_KEY)
    if isinstance(raw, int) and raw > 0:
        await cache.increment(_CHROME_GEN_KEY, 1)
    else:
        await cache.put(_CHROME_GEN_KEY, secrets.randbits(40) + 1)
    services_of(ChromeCache).clear()
    await bump_page_cache_generation()


def _l2_key(gen: int, namespace: str, locale: str, key: str) -> str:
    return f"karu_pages:chrome:v{gen}:{namespace}:{locale}:{key}"


async def cached_chrome_lookup[T](
    namespace: str,
    locale: str,
    key: str,
    loader: Callable[[], Awaitable[T]],
) -> T:
    """Read through per-app L1 → shared L2 ``app.cache`` → ``loader()``.

    Bypasses L1 and L2 cleanly when caching is disabled (``cache_ttl == 0``).
    """
    ttl = effective_chrome_ttl()
    if ttl <= 0:
        return await loader()

    app = require_app("karu_pages")
    l1 = services_of(ChromeCache)
    gen = await current_chrome_generation()
    l1.observe_generation(gen)
    mem_key = (namespace, gen, locale, key)

    hit, value = l1.get(mem_key)
    if hit:
        return value

    lock = l1.acquire_lock_ref(mem_key)
    try:
        async with lock:
            hit, value = l1.get(mem_key)
            if hit:
                return value

            cache_key = _l2_key(gen, namespace, locale, key)
            cached = await app.cache.get(cache_key)
            if isinstance(cached, dict) and "__hit__" in cached:
                val = cached["value"]
                l1.put(mem_key, val, ttl=ttl)
                return _clone_cached(val)

            fresh = await loader()
            await app.cache.put(cache_key, {"__hit__": True, "value": fresh}, ttl=ttl)
            l1.put(mem_key, fresh, ttl=ttl)
            return _clone_cached(fresh)
    finally:
        l1.release_lock_ref(mem_key, lock)
