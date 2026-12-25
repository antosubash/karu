"""Per-App FeatureManager, ScopedFeatures fluent view, and UnitScope memoization."""

from __future__ import annotations

import dataclasses
import logging
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.callables import await_if_needed, takes_positional
from karu._internal.json import copy_value, json_value
from karu._internal.scope import current_tx, current_unit
from karu.feature.rollout import Rollout
from karu.feature.scope import serialize_scope
from karu.feature.store import MemoryFeatureStore
from karu.feature.types import (
    OVERRIDES,
    FeatureDefinition,
    FeatureStore,
    normalize_feature_names,
    validate_feature_definition,
    validate_feature_name,
)
from karu.feature.visitor import Visitor

__all__ = ["EveryoneFeatures", "FeatureManager", "ScopedFeatures"]

_logger = logging.getLogger("karu.feature")
_FEATURE_MEMO_KEY = "karu.feature.memo"
_FEATURE_TX_KEY = "karu.feature.tx_observers"

type CheckObserver = Callable[[str, str, Any], None]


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
        return await self._manager.purge_values([name])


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
        if isinstance(resolver, Rollout) and not resolver.salt:
            resolver = dataclasses.replace(resolver, salt=key)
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
            self._on_check(name, scope_key, copy_value(value))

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
            val = memo[cache_key]
        else:
            val = await self._stored_or_resolved(key, scope_key, scope)
            if memo is not None:
                memo[cache_key] = copy_value(val)
        self._record_check(key, scope_key, val)
        return copy_value(val)

    async def _stored_or_resolved(self, key: str, scope_key: str, scope: Any) -> Any:
        found, stored = await self._stored(key, scope_key)
        if found:
            return stored
        if key not in self._definitions:
            return False
        defn = self._definitions[key]
        resolved = json_value(
            defn if isinstance(defn, bool) else await await_if_needed(defn(scope))
        )
        if isinstance(defn, Rollout) or (isinstance(defn, bool) and isinstance(scope, Visitor)):
            return resolved  # the same every time, so a row per visitor would add nothing
        if await self._store.add(key, scope_key, resolved):
            self._watch_tx_rollback()
        # An override, another check or an activate() may have come while the resolver ran: it wins.
        found, winner = await self._stored(key, scope_key)
        return winner if found else resolved

    async def _stored(self, key: str, scope_key: str) -> tuple[bool, Any]:
        """Return the override of a flag, or else the value stored for the scope."""
        override, own = (OVERRIDES, key), (key, scope_key)
        stored = await self._get_many([override, own])
        for pair in (override, own):
            if pair in stored:
                return True, stored[pair]
        return False, None

    async def _get_many(self, pairs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], Any]:
        """Read several values at once, if the store can."""
        get_many = getattr(self._store, "get_many", None)
        if callable(get_many):
            found: dict[tuple[str, str], Any] = await get_many(pairs)
            return found
        answers = {pair: await self._store.get(*pair) for pair in pairs}
        return {pair: value for pair, (found, value) in answers.items() if found}

    def overridable(self, name: str) -> str:
        """Return the key of a flag that can have an override, or raise ``ValueError``."""
        key = validate_feature_name(name)
        if key not in self._definitions:
            raise ValueError(f"Can't override {key!r}: the app defines no such feature flag.")
        return key

    async def override(self, name: str, value: Any) -> None:
        """Give every check of ``name`` this value, whatever is defined or stored.

        That includes a ``Rollout``, visitors, and scopes that were never checked. Stored values
        stay as they are, and count again after ``clear_override()``.
        """
        key = self.overridable(name)
        await self._store.set(OVERRIDES, key, json_value(value))
        self._watch_tx_rollback()
        self.drop_memos({key})

    async def clear_override(self, name: str) -> None:
        """Let the definition and the stored values of ``name`` decide again."""
        key = validate_feature_name(name)
        await self._store.delete(OVERRIDES, key)
        self._watch_tx_rollback()
        self.drop_memos({key})

    async def overrides(self) -> dict[str, Any]:
        """Return the defined flags that have an override, with its value."""
        stored = await self._get_many([(OVERRIDES, name) for name in self.defined_names()])
        return {name: value for (_overrides, name), value in stored.items()}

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
        """Run ``when_active`` or ``when_inactive``.

        ``when_active`` receives the value if it has a positional parameter without a default.
        """
        val = await self.value(name, scope=scope)
        if bool(val):
            takes_value = takes_positional(when_active, 1, default=True)
            return await await_if_needed(when_active(val) if takes_value else when_active())
        return None if when_inactive is None else await await_if_needed(when_inactive())

    def for_scope(self, scope: Any) -> ScopedFeatures:
        """Return a lightweight ``ScopedFeatures`` view bound to ``scope``."""
        return ScopedFeatures(self, scope)

    def for_everyone(self) -> EveryoneFeatures:
        """Return an ``EveryoneFeatures`` view that changes a flag for every stored scope."""
        return EveryoneFeatures(self)

    async def update_all(self, name: str, value: Any) -> int:
        """Overwrite every stored value of ``name`` and return how many scopes changed."""
        key = validate_feature_name(name)
        if isinstance(self._definitions.get(key), Rollout):
            _logger.warning(
                "feature.rollout_not_stored: %r is a Rollout, so only scopes with a stored value "
                "changed; override it or change its percentage to change the others",
                key,
            )
        updated = await self._store.update_all(key, json_value(value))
        self._watch_tx_rollback()
        self.drop_memos({key})
        return updated

    async def activate(self, name: str, scope: Any = None, value: Any = True) -> None:
        """Persist ``value`` (default ``True``) for ``(name, scope)``. An override still wins."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        await self._store.set(key, scope_key, json_value(value))
        self._watch_tx_rollback()
        self.drop_memo(key, scope_key)

    async def deactivate(self, name: str, scope: Any = None) -> None:
        """Persist ``False`` for ``(name, scope)``."""
        await self.activate(name, scope=scope, value=False)

    async def forget(self, name: str, scope: Any = None) -> None:
        """Delete stored state for ``(name, scope)`` and invalidate memo."""
        key = validate_feature_name(name)
        scope_key = serialize_scope(scope)
        await self._store.delete(key, scope_key)
        self._watch_tx_rollback()
        self.drop_memo(key, scope_key)

    async def purge(self, names: Sequence[str] | None = None) -> int:
        """Purge the stored values and overrides of ``names``, or of all features when ``None``."""
        if names is not None:
            names = normalize_feature_names(names, caller="purge")
            for name in names:
                await self._store.delete(OVERRIDES, name)
        return await self.purge_values(names)

    async def purge_values(self, names: Sequence[str] | None = None) -> int:
        """Purge the stored values of ``names``, but not their overrides."""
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
        return [name for name in await self._store.stored_names() if name != OVERRIDES]
