"""Scoped feature flags for Karu with per-UnitScope memoization."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from karu._internal.scope import require_app
from karu.feature.commands import (
    FeatureOverrideCommand,
    FeaturePurgeCommand,
    FeatureResetCommand,
)
from karu.feature.manager import EveryoneFeatures, FeatureManager, ScopedFeatures
from karu.feature.middleware import RequireFeature
from karu.feature.rollout import Rollout
from karu.feature.scope import GLOBAL_SCOPE_KEY, serialize_scope
from karu.feature.store import (
    DatabaseFeatureStore,
    MemoryFeatureStore,
    create_features_table,
    features_migration,
)
from karu.feature.types import (
    FeatureDefinition,
    FeatureResolver,
    FeatureScope,
    FeatureStore,
)
from karu.feature.visitor import IdentifyVisitor, Visitor, visitor

__all__ = [
    "GLOBAL_SCOPE_KEY",
    "DatabaseFeatureStore",
    "EveryoneFeatures",
    "FeatureDefinition",
    "FeatureManager",
    "FeatureOverrideCommand",
    "FeaturePurgeCommand",
    "FeatureResetCommand",
    "FeatureResolver",
    "FeatureScope",
    "FeatureStore",
    "IdentifyVisitor",
    "MemoryFeatureStore",
    "RequireFeature",
    "Rollout",
    "ScopedFeatures",
    "Visitor",
    "activate",
    "active",
    "all_active",
    "clear_override",
    "create_features_table",
    "deactivate",
    "features_migration",
    "flush_cache",
    "for_everyone",
    "for_scope",
    "forget",
    "inactive",
    "override",
    "overrides",
    "purge",
    "serialize_scope",
    "some_active",
    "value",
    "values",
    "visitor",
    "when",
]


def _manager(fn_name: str) -> FeatureManager:
    return require_app(fn_name).features


async def active(name: str, scope: Any = None) -> bool:
    """Return ``True`` if feature ``name`` is active for ``scope`` on the current App."""
    return await _manager("karu.feature.active()").active(name, scope=scope)


async def inactive(name: str, scope: Any = None) -> bool:
    """Return ``True`` if feature ``name`` is inactive for ``scope`` on the current App."""
    return await _manager("karu.feature.inactive()").inactive(name, scope=scope)


async def all_active(names: Iterable[str], scope: Any = None) -> bool:
    """Return ``True`` if every feature in ``names`` is active for ``scope``."""
    return await _manager("karu.feature.all_active()").all_active(names, scope=scope)


async def some_active(names: Iterable[str], scope: Any = None) -> bool:
    """Return ``True`` if at least one feature in ``names`` is active for ``scope``."""
    return await _manager("karu.feature.some_active()").some_active(names, scope=scope)


async def value(name: str, scope: Any = None) -> Any:
    """Return the resolved value for ``name`` and ``scope`` on the current App."""
    return await _manager("karu.feature.value()").value(name, scope=scope)


async def values(names: Iterable[str], scope: Any = None) -> dict[str, Any]:
    """Return a mapping of feature names to resolved values for ``scope``."""
    return await _manager("karu.feature.values()").values(names, scope=scope)


def for_scope(scope: Any) -> ScopedFeatures:
    """Return a scope-bound ``ScopedFeatures`` view on the current App."""
    return _manager("karu.feature.for_scope()").for_scope(scope)


def for_everyone() -> EveryoneFeatures:
    """Return a view that changes a flag for every scope with a stored value."""
    return _manager("karu.feature.for_everyone()").for_everyone()


async def when(
    name: str,
    when_active: Callable[..., Any],
    when_inactive: Callable[..., Any] | None = None,
    *,
    scope: Any = None,
) -> Any:
    """Invoke ``when_active`` or ``when_inactive`` based on feature ``name``."""
    return await _manager("karu.feature.when()").when(name, when_active, when_inactive, scope=scope)


async def activate(name: str, scope: Any = None, value: Any = True) -> None:
    """Activate ``name`` with ``value`` for ``scope`` on the current App."""
    await _manager("karu.feature.activate()").activate(name, scope=scope, value=value)


async def deactivate(name: str, scope: Any = None) -> None:
    """Deactivate ``name`` for ``scope`` on the current App."""
    await _manager("karu.feature.deactivate()").deactivate(name, scope=scope)


async def forget(name: str, scope: Any = None) -> None:
    """Forget stored state for ``(name, scope)`` on the current App."""
    await _manager("karu.feature.forget()").forget(name, scope=scope)


async def purge(names: Sequence[str] | None = None) -> int:
    """Purge stored values for ``names`` (or all features) on the current App."""
    return await _manager("karu.feature.purge()").purge(names)


async def override(name: str, value: Any) -> None:
    """Give every check of ``name`` this value, whatever is defined or stored."""
    await _manager("karu.feature.override()").override(name, value)


async def clear_override(name: str) -> None:
    """Let the definition and the stored values of ``name`` decide again."""
    await _manager("karu.feature.clear_override()").clear_override(name)


async def overrides() -> dict[str, Any]:
    """Return the defined flags that have an override, with its value."""
    return await _manager("karu.feature.overrides()").overrides()


def flush_cache() -> None:
    """Clear the active UnitScope's feature memoization cache on the current App."""
    _manager("karu.feature.flush_cache()").flush_cache()
