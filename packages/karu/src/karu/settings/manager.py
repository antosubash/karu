"""Per-App SettingsManager with UnitScope memoization and per-App TTL snapshot caching."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any, overload

from karu import dates as karu_dates
from karu._internal.callables import await_if_needed
from karu._internal.json import copy_value
from karu._internal.protocols import Clock
from karu._internal.scope import current_tx, current_unit
from karu.settings.store import MemorySettingsStore
from karu.settings.types import (
    Setting,
    SettingStore,
    resolve_setting_key,
    validate_setting_value,
)

__all__ = ["SettingsManager"]

_SETTINGS_MEMO_KEY = "karu.settings.memo"
_UNSET: Any = object()
_IMMUTABLE_TYPES = (str, int, float, bool, type(None))

type ReadObserver = Callable[[str, Any], None]


def _maybe_copy(value: Any) -> Any:
    """Avoid deepcopy overhead for immutable primitives (str, int, float, bool, None)."""
    return value if type(value) in _IMMUTABLE_TYPES else copy_value(value)


class _TxCacheObserver:
    """Flush UnitScope memo on rollback and invalidate the App snapshot on commit."""

    __slots__ = ("_manager",)

    def __init__(self, manager: SettingsManager) -> None:
        self._manager = manager

    def on_savepoint(self) -> None:
        return None

    def on_release(self) -> None:
        return None

    def on_commit(self) -> None:
        self._manager._invalidate_snapshot()

    def on_rollback(self) -> None:
        self._manager._clear_unit_memo()


class SettingsManager:
    """Per-App runtime settings manager with UnitScope memoization and short TTL snapshot cache.

    Reading an unset key returns its definition's default without writing to the store, so code
    default updates continue to take effect for untouched settings. Outside an active database
    transaction, reads are served from a per-App snapshot of ``store.get_all()`` refreshed every
    ``cache_ttl`` seconds (default ``5.0``), keeping hot-path reads at ~1-2 us with zero DB
    queries per request. Writes immediately update or invalidate the snapshot.
    """

    def __init__(
        self,
        store: SettingStore | None = None,
        definitions: Iterable[Setting[Any]] | Mapping[str, Setting[Any]] | None = None,
        *,
        on_read: ReadObserver | None = None,
        cache_ttl: float = 5.0,
        clock: Clock | None = None,
        version_cache: Any = None,
        version_key: str = "karu:settings:version",
    ) -> None:
        self._store: SettingStore = store if store is not None else MemorySettingsStore()
        self._definitions: dict[str, Setting[Any]] = {}
        self._on_read: ReadObserver | None = on_read
        self._cache_ttl: float = max(0.0, float(cache_ttl))
        self._clock: Clock | None = clock
        self._version_cache: Any = version_cache
        self._version_key: str = version_key
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_at: datetime | None = None
        self._snapshot_version: Any = None
        self._snapshot_gen: int = 0
        self._tx_observer = _TxCacheObserver(self)
        if definitions is not None:
            items = definitions.values() if isinstance(definitions, Mapping) else definitions
            for setting in items:
                self.define(setting)

    @property
    def store(self) -> SettingStore:
        return self._store

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else karu_dates.now()

    def _invalidate_snapshot(self) -> None:
        self._snapshot_gen += 1
        self._snapshot = None
        self._snapshot_at = None
        self._snapshot_version = None

    async def _read_shared_version(self) -> Any:
        if self._version_cache is None:
            return None
        try:
            return await self._version_cache.get(self._version_key)
        except Exception:
            return None

    async def _bump_shared_version(self) -> None:
        if self._version_cache is None:
            return
        try:
            await self._version_cache.increment(self._version_key)
        except Exception:
            return

    def _fresh_snapshot(self) -> dict[str, Any] | None:
        if self._cache_ttl <= 0 or self._snapshot is None or self._snapshot_at is None:
            return None
        elapsed = (self._now() - self._snapshot_at).total_seconds()
        if 0.0 <= elapsed < self._cache_ttl:
            return self._snapshot
        self._invalidate_snapshot()
        return None

    async def _load_snapshot(self) -> dict[str, Any]:
        remote_version = await self._read_shared_version()
        snap = self._fresh_snapshot()
        if snap is not None and (
            self._version_cache is None or remote_version == self._snapshot_version
        ):
            return snap
        gen = self._snapshot_gen
        loaded = await self._store.get_all()
        if self._cache_ttl > 0 and self._snapshot_gen == gen:
            self._snapshot = loaded
            self._snapshot_at = self._now()
            self._snapshot_version = remote_version
        return loaded

    def defined_keys(self) -> list[str]:
        """Return sorted keys of all registered settings."""
        return sorted(self._definitions)

    def definition(self, key: str | Setting[Any]) -> Setting[Any] | None:
        """Return the ``Setting`` definition for ``key``, or ``None``."""
        return self._definitions.get(resolve_setting_key(key))

    def definitions_snapshot(self) -> dict[str, Setting[Any]]:
        """Return a shallow copy of all registered setting definitions."""
        return dict(self._definitions)

    def define(self, setting: Setting[Any], *, overwrite: bool = False) -> None:
        """Register a typed ``Setting`` definition."""
        if not isinstance(setting, Setting):
            raise TypeError(f"Expected a Setting instance, got {type(setting).__name__}.")
        if not overwrite and setting.key in self._definitions:
            raise ValueError(f"Duplicate setting key: {setting.key!r}.")
        self._definitions[setting.key] = setting
        self.drop_memo(setting.key)

    def _unit_bucket[T](
        self,
        key: str,
        factory: Callable[[], T],
        *,
        create: bool = True,
    ) -> T | None:
        unit = current_unit()
        if unit is None:
            return None
        by_mgr: weakref.WeakKeyDictionary[SettingsManager, T] | None = unit.get_extra(key)
        if by_mgr is None:
            if not create:
                return None
            by_mgr = weakref.WeakKeyDictionary()
            unit.set_extra(key, by_mgr)
        bucket = by_mgr.get(self)
        if bucket is None:
            if not create:
                return None
            bucket = factory()
            by_mgr[self] = bucket
        return bucket

    def _memo(self, *, create: bool = True) -> dict[str, Any] | None:
        return self._unit_bucket(_SETTINGS_MEMO_KEY, dict, create=create)

    def _watch_tx(self) -> None:
        tx = current_tx()
        if tx is None:
            return
        add_observer = getattr(tx, "add_observer", None)
        if not callable(add_observer):
            return
        if self._tx_observer not in getattr(tx, "_observers", ()):
            add_observer(self._tx_observer)

    def _record_read(self, key: str, value: Any) -> None:
        if self._on_read is not None:
            self._on_read(key, _maybe_copy(value))

    def drop_memo(self, key: str | Setting[Any]) -> None:
        """Remove ``key`` from the active UnitScope's memo."""
        cleaned = resolve_setting_key(key)
        memo = self._memo(create=False)
        if memo is not None:
            memo.pop(cleaned, None)

    def _clear_unit_memo(self) -> None:
        unit = current_unit()
        if unit is None:
            return
        by_mgr: weakref.WeakKeyDictionary[SettingsManager, dict[str, Any]] | None = unit.get_extra(
            _SETTINGS_MEMO_KEY
        )
        if by_mgr is not None:
            by_mgr.pop(self, None)

    def flush_cache(self) -> None:
        """Clear both the active UnitScope's memo and this manager's TTL snapshot."""
        self._clear_unit_memo()
        self._invalidate_snapshot()

    @overload
    def cached[T](self, key: Setting[T]) -> T: ...

    @overload
    def cached(self, key: str) -> Any: ...

    def cached(self, key: str | Setting[Any]) -> Any:
        """Synchronously return the memoized, snapshot, or in-memory value of ``key``."""
        cleaned = resolve_setting_key(key)
        memo = self._memo(create=False)
        if memo is not None and cleaned in memo:
            return _maybe_copy(memo[cleaned])
        if current_tx() is None:
            snap = self._fresh_snapshot()
            if snap is not None and cleaned in snap:
                return _maybe_copy(snap[cleaned])
        peek = getattr(self._store, "peek", None)
        if callable(peek):
            found, stored = peek(cleaned)
            if found:
                return _maybe_copy(stored)
        defn = self._definitions.get(cleaned)
        if defn is None:
            raise KeyError(f"Unknown setting: {cleaned!r}.")
        return _maybe_copy(defn.default)

    @overload
    async def get[T](self, key: Setting[T], default: T = ...) -> T: ...

    @overload
    async def get(self, key: str, default: Any = _UNSET) -> Any: ...

    async def get(self, key: str | Setting[Any], default: Any = _UNSET) -> Any:
        """Return the current value of ``key`` (stored override or definition default)."""
        cleaned = resolve_setting_key(key)
        memo = self._memo(create=True)
        if memo is not None and cleaned in memo:
            val = memo[cleaned]
            self._record_read(cleaned, val)
            return _maybe_copy(val)

        if current_tx() is None and self._cache_ttl > 0:
            snap = await self._load_snapshot()
            found = cleaned in snap
            stored = snap.get(cleaned)
        else:
            found, stored = await self._store.get(cleaned)

        if found:
            val = stored
        elif cleaned in self._definitions:
            val = self._definitions[cleaned].default
        elif default is not _UNSET:
            self._record_read(cleaned, default)
            return _maybe_copy(default)
        else:
            raise KeyError(f"Unknown setting: {cleaned!r}.")

        if memo is not None:
            memo[cleaned] = _maybe_copy(val)
        self._record_read(cleaned, val)
        return _maybe_copy(val)

    async def all(self) -> dict[str, Any]:
        """Return ``{key: current_value}`` for every defined setting in one store read."""
        if current_tx() is None and self._cache_ttl > 0:
            stored = await self._load_snapshot()
        else:
            stored = await self._store.get_all()
        memo = self._memo(create=True)
        result: dict[str, Any] = {}
        for key, defn in sorted(self._definitions.items()):
            val = stored.get(key, defn.default)
            if memo is not None:
                memo[key] = _maybe_copy(val)
            result[key] = _maybe_copy(val)
        return result

    async def overrides(self) -> dict[str, Any]:
        """Return ``{key: stored_value}`` for defined settings that currently have an override."""
        should_cache = current_tx() is None and self._cache_ttl > 0
        remote_version = await self._read_shared_version() if should_cache else None
        gen = self._snapshot_gen
        stored = await self._store.get_all()
        if should_cache and self._snapshot_gen == gen:
            self._snapshot = stored
            self._snapshot_at = self._now()
            self._snapshot_version = remote_version
        return {key: _maybe_copy(stored[key]) for key in sorted(self._definitions) if key in stored}

    async def _on_write(self) -> None:
        tx = current_tx()
        if tx is not None:
            self._watch_tx()
            await await_if_needed(tx.after_commit(self._bump_shared_version))
        else:
            self._invalidate_snapshot()
            await self._bump_shared_version()

    @overload
    async def set[T](self, key: Setting[T], value: T) -> T: ...

    @overload
    async def set(self, key: str, value: Any) -> Any: ...

    async def set(self, key: str | Setting[Any], value: Any) -> Any:
        """Validate and persist an override for a defined setting."""
        cleaned = resolve_setting_key(key)
        defn = self._definitions.get(cleaned)
        if defn is None:
            raise KeyError(f"Can't set {cleaned!r}: the app defines no such setting.")
        normalized = validate_setting_value(defn, value)
        await self._store.set(cleaned, normalized)
        await self._on_write()
        memo = self._memo(create=False)
        if memo is not None:
            memo[cleaned] = _maybe_copy(normalized)
        return _maybe_copy(normalized)

    async def reset(self, key: str | Setting[Any]) -> None:
        """Delete any stored override for ``key`` so it falls back to its default."""
        cleaned = resolve_setting_key(key)
        if cleaned not in self._definitions:
            raise KeyError(f"Can't reset {cleaned!r}: the app defines no such setting.")
        await self._store.delete(cleaned)
        await self._on_write()
        self.drop_memo(cleaned)
