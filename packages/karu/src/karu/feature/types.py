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
]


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
