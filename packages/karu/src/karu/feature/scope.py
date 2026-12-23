"""Scope serialization for Karu feature flags."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from karu.feature.types import FeatureScope

GLOBAL_SCOPE_KEY = "__global__"

__all__ = ["GLOBAL_SCOPE_KEY", "serialize_scope"]


def _format_object_key(scope: Any, key: Any, source: str) -> str:
    if isinstance(key, (str, int, UUID)) and not isinstance(key, bool):
        if isinstance(key, str) and not key:
            raise TypeError(
                f"Cannot serialize feature scope {type(scope).__qualname__!r}: "
                f"{source} must be non-empty, got {key!r}."
            )
        return f"{type(scope).__qualname__}:{key}"
    raise TypeError(
        f"Cannot serialize feature scope {type(scope).__qualname__!r}: "
        f"{source} must be a non-empty str, int, or UUID, got {key!r}."
    )


def serialize_scope(scope: Any) -> str:
    """Serialize a feature flag scope to a stable string key.

    Supported inputs:
    - ``None`` -> ``"__global__"``
    - ``FeatureScope`` -> ``scope.feature_scope_id()``
    - ``str`` -> ``f"str:{scope}"``
    - ``int`` (excluding ``bool``) -> ``f"int:{scope}"``
    - ``RouteKeyable`` or objects with a non-empty ``route_key()`` / ``id`` attribute ->
      ``f"{type(scope).__qualname__}:{key}"``

    Raises ``TypeError`` for unsupported or unserializable objects.
    """
    if scope is None:
        return GLOBAL_SCOPE_KEY

    if isinstance(scope, FeatureScope):
        scope_id = scope.feature_scope_id()
        if not isinstance(scope_id, str) or not scope_id:
            raise TypeError(
                f"{type(scope).__qualname__}.feature_scope_id() must return a non-empty str, "
                f"got {scope_id!r}."
            )
        return scope_id

    if isinstance(scope, bool):
        raise TypeError(
            "Feature scope cannot be a bool; pass None, str, int, model, or FeatureScope."
        )

    if isinstance(scope, str):
        return f"str:{scope}"

    if isinstance(scope, int):
        return f"int:{scope}"

    route_key_fn = getattr(scope, "route_key", None)
    if callable(route_key_fn):
        try:
            key = route_key_fn()
        except ValueError as exc:
            raise TypeError(
                f"Cannot serialize feature scope {type(scope).__qualname__!r}: {exc}"
            ) from exc
        return _format_object_key(scope, key, "route_key()")

    if hasattr(scope, "id"):
        return _format_object_key(scope, scope.id, "id attribute")

    raise TypeError(
        f"Cannot serialize feature scope of type {type(scope).__qualname__!r}. "
        "Implement FeatureScope.feature_scope_id(), RouteKeyable.route_key(), "
        "or pass None, str, int, or a model with an id."
    )
