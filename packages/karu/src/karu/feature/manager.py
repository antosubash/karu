"""Per-App FeatureManager, ScopedFeatures fluent view, and UnitScope memoization."""

from __future__ import annotations

import copy
import inspect
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.scope import current_tx, current_unit
from karu.feature.scope import serialize_scope
from karu.feature.store import MemoryFeatureStore
from karu.feature.types import (
    FeatureDefinition,
    FeatureStore,
    normalize_feature_names,
    validate_feature_definition,
    validate_feature_name,
)

__all__ = ["FeatureManager", "ScopedFeatures"]

_FEATURE_MEMO_KEY = "karu.feature.memo"
_FEATURE_TX_KEY = "karu.feature.tx_observers"

type CheckObserver = Callable[[str, str, Any], None]


def _clone_value(val: Any) -> Any:
    if val is None or type(val) in (bool, int, float, str):
        return val
    return copy.deepcopy(val)


class _RollbackFlushObserver:
    """Flush a FeatureManager's UnitScope memo if an active DB transaction rolls back."""

    __slots__ = ("_manager", "_tx_id", "_watched")

    def __init__(self, manager: FeatureManager, tx_id: int, watched: set[int]) -> None:
        self._manager = manager
        self._tx_id = tx_id
        self._watched = watched

    def on_savepoint(self) -> None:
        return None

    def on_release(self) -> None:
        return None

    def on_commit(self) -> None:
        self._watched.discard(self._tx_id)

    def on_rollback(self) -> None:
        self._manager.flush_cache()
        if current_tx() is None:
            self._watched.discard(self._tx_id)


async def _invoke_callback(fn: Callable[..., Any], value: Any, *, pass_value: bool) -> Any:
    if pass_value:
        try:
            sig = inspect.signature(fn)
            params = list(sig.parameters.values())
            accepts_arg = any(
                p.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
                for p in params
            )
        except (TypeError, ValueError):
            accepts_arg = True
        res = fn(value) if accepts_arg else fn()
    else:
        res = fn()
    return await res if inspect.isawaitable(res) else res


class ScopedFeatures:
    """Lightweight scope-bound view over a ``FeatureManager``."""

    __slots__ = ("_manager", "_scope")

    def __init__(self, manager: FeatureManager, scope: Any) -> None:
        self._manager = manager
        self._scope = scope

    @property
    def scope(self) -> Any:
        return self._scope

    async def active(self, name: str) -> bool:
        return await self._manager.active(name, scope=self._scope)

    async def inactive(self, name: str) -> bool:
        return await self._manager.inactive(name, scope=self._scope)

    async def all_active(self, names: Iterable[str]) -> bool:
        return await self._manager.all_active(names, scope=self._scope)

    async def some_active(self, names: Iterable[str]) -> bool:
        return await self._manager.some_active(names, scope=self._scope)

    async def value(self, name: str) -> Any:
        return await self._manager.value(name, scope=self._scope)

    async def values(self, names: Iterable[str]) -> dict[str, Any]:
        return await self._manager.values(names, scope=self._scope)

    async def when(
        self,
        name: str,
        when_active: Callable[..., Any],
        when_inactive: Callable[..., Any] | None = None,
    ) -> Any:
        return await self._manager.when(name, when_active, when_inactive, scope=self._scope)

    async def activate(self, name: str, value: Any = True) -> None:
        await self._manager.activate(name, scope=self._scope, value=value)

    async def deactivate(self, name: str) -> None:
        await self._manager.deactivate(name, scope=self._scope)

    async def forget(self, name: str) -> None:
        await self._manager.forget(name, scope=self._scope)


class EveryoneFeatures:
    """Change a feature flag for every scope at once; each call returns how many it changed.

    ``activate`` and ``deactivate`` only touch scopes that already have a stored value. A scope
    that was never checked still runs the flag's resolver on its first check.
    """

    __slots__ = ("_manager",)

    def __init__(self, manager: FeatureManager) -> None:
        self._manager = manager

    async def activate(self, name: str, value: Any = True) -> int:
        """Set ``value`` (default ``True``) on every stored scope of ``name``."""
        return await self._manager.update_all(name, value)

    async def deactivate(self, name: str) -> int:
        """Set ``False`` on every stored scope of ``name``."""
        return await self._manager.update_all(name, False)

    async def forget(self, name: str) -> int:
        """Delete every stored value of ``name`` so each scope is resolved again."""
        return await self._manager.purge([name])


class FeatureManager:
    """Per-App scoped feature flag manager with UnitScope-isolated memoization."""

    def __init__(
        self,
        store: FeatureStore | None = None,
        definitions: Mapping[str, FeatureDefinition] | None = None,
        *,
        on_check: CheckObserver | None = None,
    ) -> None:
        self._store: FeatureStore = store if store is not None else MemoryFeatureStore()
        self._definitions: dict[str, FeatureDefinition] = {}
        self._on_check: CheckObserver | None = on_check
        if definitions is not None:
            for name, resolver in definitions.items():
                self.define(name, resolver)

    @property
    def store(self) -> FeatureStore:
        return self._store

    def defined_names(self) -> list[str]:
        """Return sorted names of all defined feature flags."""
        return sorted(self._definitions)

    def definitions_snapshot(self) -> dict[str, FeatureDefinition]:
        """Return a shallow copy of registered feature definitions."""
        return dict(self._definitions)

    def define(
        self,
        name: str,
        resolver: FeatureDefinition,
        *,
        overwrite: bool = False,
    ) -> None:
        """Register a feature flag resolver or static boolean."""
        key = validate_feature_definition(name, resolver)
        if not overwrite and key in self._definitions:
            raise ValueError(f"Duplicate feature flag name: {key!r}.")
        self._definitions[key] = resolver
        self.drop_memos({key})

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
        by_mgr: weakref.WeakKeyDictionary[FeatureManager, T] | None = unit.get_extra(key)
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

    def _memo(self, *, create: bool = True) -> dict[tuple[str, str], Any] | None:
        return self._unit_bucket(_FEATURE_MEMO_KEY, dict, create=create)

    def _watch_tx_rollback(self) -> None:
        tx = current_tx()
        if tx is None:
            return
        add_observer = getattr(tx, "add_observer", None)
        if not callable(add_observer):
            return
        watched = self._unit_bucket(_FEATURE_TX_KEY, set, create=True)
        if watched is None:
            return
        tx_id = id(tx)
        if tx_id not in watched:
            watched.add(tx_id)
            add_observer(_RollbackFlushObserver(self, tx_id, watched))

    def _record_check(self, name: str, scope_key: str, value: Any) -> None:
        if self._on_check is not None:
            self._on_check(name, scope_key, _clone_value(value))

    def set_memo(self, name: str, scope_key: str, value: Any) -> None:
        """Write ``value`` into the active UnitScope's memo for ``(name, scope_key)``."""
        memo = self._memo(create=True)
        if memo is not None:
            memo[(name, scope_key)] = _clone_value(value)

    def drop_memo(self, name: str, scope_key: str) -> None:
        """Remove ``(name, scope_key)`` from the active UnitScope's memo."""
        memo = self._memo(create=False)
        if memo is not None:
            memo.pop((name, scope_key), None)

    def drop_memos(self, names: set[str]) -> None:
        memo = self._memo(create=False)
        if memo is not None:
            for key in [k for k in memo if k[0] in names]:
                del memo[key]

    def flush_cache(self) -> None:
        """Clear the active UnitScope's feature memoization cache for this manager."""
        unit = current_unit()
        if unit is None:
            return
        by_mgr: weakref.WeakKeyDictionary[FeatureManager, dict[tuple[str, str], Any]] | None = (
            unit.get_extra(_FEATURE_MEMO_KEY)
        )
        if by_mgr is not None:
            by_mgr.pop(self, None)

    async def value(self, name: str, scope: Any = None) -> Any:
        """Return the resolved value for ``name`` and ``scope`` (memoized per UnitScope)."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        memo = self._memo(create=True)
        cache_key = (key, scope_key)
        if memo is not None and cache_key in memo:
            val = _clone_value(memo[cache_key])
            self._record_check(key, scope_key, val)
            return val

        found, stored_val = await self._store.get(key, scope_key)
        if found:
            if memo is not None:
                memo[cache_key] = _clone_value(stored_val)
            out = _clone_value(stored_val)
            self._record_check(key, scope_key, out)
            return out

        if key not in self._definitions:
            if memo is not None:
                memo[cache_key] = False
            self._record_check(key, scope_key, False)
            return False

        defn = self._definitions[key]
        if isinstance(defn, bool):
            resolved: Any = defn
        else:
            raw = defn(scope)
            resolved = await raw if inspect.isawaitable(raw) else raw

        await self._store.set(key, scope_key, resolved)
        self._watch_tx_rollback()
        if memo is not None:
            memo[cache_key] = _clone_value(resolved)
        self._record_check(key, scope_key, resolved)
        return _clone_value(resolved)

    async def values(self, names: Iterable[str], scope: Any = None) -> dict[str, Any]:
        """Return a mapping of feature names to their resolved values for ``scope``."""
        name_list = normalize_feature_names(names, caller="values")
        return {name: await self.value(name, scope=scope) for name in name_list}

    async def active(self, name: str, scope: Any = None) -> bool:
        """Return ``True`` if ``name`` resolves to a truthy value for ``scope``."""
        return bool(await self.value(name, scope=scope))

    async def inactive(self, name: str, scope: Any = None) -> bool:
        """Return ``True`` if ``name`` resolves to a falsy value for ``scope``."""
        return not await self.active(name, scope=scope)

    async def all_active(self, names: Iterable[str], scope: Any = None) -> bool:
        """Return ``True`` if every feature in ``names`` is active for ``scope``."""
        for name in normalize_feature_names(names, caller="all_active"):
            if not await self.active(name, scope=scope):
                return False
        return True

    async def some_active(self, names: Iterable[str], scope: Any = None) -> bool:
        """Return ``True`` if at least one feature in ``names`` is active for ``scope``."""
        for name in normalize_feature_names(names, caller="some_active"):
            if await self.active(name, scope=scope):
                return True
        return False

    async def when(
        self,
        name: str,
        when_active: Callable[..., Any],
        when_inactive: Callable[..., Any] | None = None,
        *,
        scope: Any = None,
    ) -> Any:
        """Run ``when_active`` (receiving the value if accepted) or ``when_inactive``."""
        val = await self.value(name, scope=scope)
        if bool(val):
            return await _invoke_callback(when_active, val, pass_value=True)
        if when_inactive is not None:
            return await _invoke_callback(when_inactive, val, pass_value=False)
        return None

    def for_scope(self, scope: Any) -> ScopedFeatures:
        """Return a lightweight ``ScopedFeatures`` view bound to ``scope``."""
        return ScopedFeatures(self, scope)

    def for_everyone(self) -> EveryoneFeatures:
        """Return an ``EveryoneFeatures`` view that changes a flag for every stored scope."""
        return EveryoneFeatures(self)

    async def update_all(self, name: str, value: Any) -> int:
        """Overwrite every stored value of ``name`` and return how many scopes changed."""
        key = validate_feature_name(name)
        updated = await self._store.update_all(key, value)
        self._watch_tx_rollback()
        self.drop_memos({key})
        return updated

    async def activate(self, name: str, scope: Any = None, value: Any = True) -> None:
        """Persist ``value`` (default ``True``) for ``(name, scope)`` and update memo."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        await self._store.set(key, scope_key, value)
        self._watch_tx_rollback()
        self.set_memo(key, scope_key, value)

    async def deactivate(self, name: str, scope: Any = None) -> None:
        """Persist ``False`` for ``(name, scope)`` and update memo."""
        await self.activate(name, scope=scope, value=False)

    async def forget(self, name: str, scope: Any = None) -> None:
        """Delete stored state for ``(name, scope)`` and invalidate memo."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        await self._store.delete(key, scope_key)
        self._watch_tx_rollback()
        self.drop_memo(key, scope_key)

    async def purge(self, names: Sequence[str] | None = None) -> int:
        """Purge stored values for ``names`` (or all features when ``None``) and invalidate memo."""
        normalized: list[str] | None = (
            normalize_feature_names(names, caller="purge") if names is not None else None
        )
        removed = await self._store.purge(normalized)
        self._watch_tx_rollback()
        if normalized is None:
            self.flush_cache()
        else:
            self.drop_memos(set(normalized))
        return removed

    async def stored_names(self) -> list[str]:
        """Return sorted feature names that currently have stored entries."""
        return await self._store.stored_names()
