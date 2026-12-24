"""Core protocols and type aliases for Karu's scoped feature flags."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, Protocol, runtime_checkable

type FeatureResolver = Callable[[Any], Any]
type FeatureDefinition = FeatureResolver | bool

__all__ = [
    "FeatureDefinition",
    "FeatureResolver",
    "FeatureScope",
    "FeatureStore",
    "normalize_feature_names",
    "register_feature_definition",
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


def register_feature_definition(
    target: dict[str, Any],
    name: str,
    resolver: Any,
    errors: list[Exception],
) -> None:
    """Validate and insert a feature definition into ``target``, appending errors."""
    try:
        key = validate_feature_definition(name, resolver)
    except (ValueError, TypeError) as exc:
        errors.append(exc)
        return
    if key in target:
        errors.append(ValueError(f"Duplicate feature flag name: {key!r}."))
        return
    target[key] = resolver


def normalize_feature_names(
    names: Iterable[str],
    *,
    caller: str,
    validate: bool = True,
) -> list[str]:
    """Validate an iterable of feature names, rejecting bare ``str`` or ``bytes``."""
    if isinstance(names, (str, bytes)):
        raise TypeError(
            f"{caller}() expects an iterable of feature names (e.g. ['beta']), "
            "not a bare str/bytes."
        )
    if validate:
        return [validate_feature_name(n) for n in names]
    return list(names)


@runtime_checkable
class FeatureScope(Protocol):
    """Object that provides an explicit, stable feature-flag scope identifier."""

    def feature_scope_id(self) -> str: ...


@runtime_checkable
class FeatureStore(Protocol):
    """Persistence backend for resolved feature flag values."""

    async def get(self, name: str, scope_key: str) -> tuple[bool, Any]: ...

    async def set(self, name: str, scope_key: str, value: Any) -> None: ...

    async def add(self, name: str, scope_key: str, value: Any) -> bool:
        """Store ``value`` only if nothing is stored yet; return whether it was stored."""
        ...

    async def update_all(self, name: str, value: Any) -> int:
        """Set ``value`` on every scope already stored for ``name``; return how many."""
        ...

    async def delete(self, name: str, scope_key: str) -> None: ...

    async def purge(self, names: Sequence[str] | None = None) -> int: ...

    async def stored_names(self) -> list[str]: ...
