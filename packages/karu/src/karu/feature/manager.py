"""Per-App FeatureManager, ScopedFeatures fluent view, and UnitScope memoization."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.scope import current_unit
from karu.feature.scope import serialize_scope
from karu.feature.store import MemoryFeatureStore
from karu.feature.types import FeatureDefinition, FeatureStore

__all__ = ["FeatureManager", "ScopedFeatures"]

_FEATURE_MEMO_KEY = "karu.feature.memo"

type CheckObserver = Callable[[str, str, Any], None]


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
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Feature name must be a non-empty string, got {name!r}.")
        if not isinstance(resolver, bool) and not callable(resolver):
            raise TypeError(
                f"Feature {name!r} resolver must be a bool or callable, got {resolver!r}."
            )
        key = name.strip()
        if not overwrite and key in self._definitions:
            raise ValueError(f"Duplicate feature flag name: {key!r}.")
        self._definitions[key] = resolver

    def _memo(self, *, create: bool = True) -> dict[tuple[str, str], Any] | None:
        unit = current_unit()
        if unit is None:
            return None
        by_mgr: dict[int, dict[tuple[str, str], Any]] | None = unit.get_extra(_FEATURE_MEMO_KEY)
        if by_mgr is None:
            if not create:
                return None
            by_mgr = {}
            unit.set_extra(_FEATURE_MEMO_KEY, by_mgr)
        mgr_id = id(self)
        memo = by_mgr.get(mgr_id)
        if memo is None:
            if not create:
                return None
            memo = {}
            by_mgr[mgr_id] = memo
        return memo

    def _record_check(self, name: str, scope_key: str, value: Any) -> None:
        if self._on_check is not None:
            self._on_check(name, scope_key, value)

    def _set_memo(self, name: str, scope_key: str, value: Any) -> None:
        memo = self._memo(create=True)
        if memo is not None:
            memo[(name, scope_key)] = value

    def _drop_memo(self, name: str, scope_key: str) -> None:
        memo = self._memo(create=False)
        if memo is not None:
            memo.pop((name, scope_key), None)

    def flush_cache(self) -> None:
        """Clear the active UnitScope's feature memoization cache for this manager."""
        unit = current_unit()
        if unit is None:
            return
        by_mgr: dict[int, dict[tuple[str, str], Any]] | None = unit.get_extra(_FEATURE_MEMO_KEY)
        if by_mgr is not None:
            by_mgr.pop(id(self), None)

    async def value(self, name: str, scope: Any = None) -> Any:
        """Return the resolved value for ``name`` and ``scope`` (memoized per UnitScope)."""
        scope_key = serialize_scope(scope)
        memo = self._memo(create=True)
        cache_key = (name, scope_key)
        if memo is not None and cache_key in memo:
            val = memo[cache_key]
            self._record_check(name, scope_key, val)
            return val

        found, stored_val = await self._store.get(name, scope_key)
        if found:
            if memo is not None:
                memo[cache_key] = stored_val
            self._record_check(name, scope_key, stored_val)
            return stored_val

        if name not in self._definitions:
            self._record_check(name, scope_key, False)
            return False

        defn = self._definitions[name]
        if isinstance(defn, bool):
            resolved: Any = defn
        else:
            raw = defn(scope)
            resolved = await raw if inspect.isawaitable(raw) else raw

        await self._store.set(name, scope_key, resolved)
        if memo is not None:
            memo[cache_key] = resolved
        self._record_check(name, scope_key, resolved)
        return resolved

    async def values(self, names: Iterable[str], scope: Any = None) -> dict[str, Any]:
        """Return a mapping of feature names to their resolved values for ``scope``."""
        return {name: await self.value(name, scope=scope) for name in names}

    async def active(self, name: str, scope: Any = None) -> bool:
        """Return ``True`` if ``name`` resolves to a truthy value for ``scope``."""
        return bool(await self.value(name, scope=scope))

    async def inactive(self, name: str, scope: Any = None) -> bool:
        """Return ``True`` if ``name`` resolves to a falsy value for ``scope``."""
        return not await self.active(name, scope=scope)

    async def all_active(self, names: Iterable[str], scope: Any = None) -> bool:
        """Return ``True`` if every feature in ``names`` is active for ``scope``."""
        for name in names:
            if not await self.active(name, scope=scope):
                return False
        return True

    async def some_active(self, names: Iterable[str], scope: Any = None) -> bool:
        """Return ``True`` if at least one feature in ``names`` is active for ``scope``."""
        for name in names:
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

    async def activate(self, name: str, scope: Any = None, value: Any = True) -> None:
        """Persist ``value`` (default ``True``) for ``(name, scope)`` and update memo."""
        scope_key = serialize_scope(scope)
        await self._store.set(name, scope_key, value)
        self._set_memo(name, scope_key, value)

    async def deactivate(self, name: str, scope: Any = None) -> None:
        """Persist ``False`` for ``(name, scope)`` and update memo."""
        await self.activate(name, scope=scope, value=False)

    async def forget(self, name: str, scope: Any = None) -> None:
        """Delete stored state for ``(name, scope)`` and invalidate memo."""
        scope_key = serialize_scope(scope)
        await self._store.delete(name, scope_key)
        self._drop_memo(name, scope_key)

    async def purge(self, names: Sequence[str] | None = None) -> int:
        """Purge stored values for ``names`` (or all features when ``None``) and invalidate memo."""
        removed = await self._store.purge(names)
        if names is None:
            self.flush_cache()
        else:
            memo = self._memo(create=False)
            if memo is not None:
                target = set(names)
                for key in [k for k in memo if k[0] in target]:
                    del memo[key]
        return removed

    async def stored_names(self) -> list[str]:
        """Return sorted feature names that currently have stored entries."""
        return await self._store.stored_names()
