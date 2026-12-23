"""Core protocols and type aliases for Karu's scoped feature flags."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol, runtime_checkable

type FeatureResolver = Callable[[Any], Any]
type FeatureDefinition = FeatureResolver | bool

__all__ = [
    "FeatureDefinition",
    "FeatureResolver",
    "FeatureScope",
    "FeatureStore",
    "validate_feature_definition",
    "validate_feature_name",
]


def validate_feature_name(name: str) -> str:
    """Validate and normalize a feature flag name."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Feature name must be a non-empty string, got {name!r}.")
    return name.strip()


def validate_feature_definition(name: str, resolver: Any) -> str:
    """Validate a feature name and resolver (bool or callable) and return the normalized name."""
    key = validate_feature_name(name)
    if not isinstance(resolver, bool) and not callable(resolver):
        raise TypeError(f"Feature {name!r} resolver must be a bool or callable, got {resolver!r}.")
    return key


@runtime_checkable
class FeatureScope(Protocol):
    """Object that provides an explicit, stable feature-flag scope identifier."""

    def feature_scope_id(self) -> str: ...


@runtime_checkable
class FeatureStore(Protocol):
    """Persistence backend for resolved feature flag values."""

    async def get(self, name: str, scope_key: str) -> tuple[bool, Any]: ...

    async def set(self, name: str, scope_key: str, value: Any) -> None: ...

    async def delete(self, name: str, scope_key: str) -> None: ...

    async def purge(self, names: Sequence[str] | None = None) -> int: ...

    async def stored_names(self) -> list[str]: ...
