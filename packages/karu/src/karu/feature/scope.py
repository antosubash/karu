"""Scope serialization for Karu feature flags."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from karu._internal.protocols import RouteKeyable
from karu.feature.types import FeatureScope

GLOBAL_SCOPE_KEY = "__global__"

__all__ = ["GLOBAL_SCOPE_KEY", "serialize_scope"]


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

    if isinstance(scope, RouteKeyable):
        key = scope.route_key()
        if key is None or isinstance(key, bool):
            raise TypeError(
                f"Cannot serialize feature scope {type(scope).__qualname__!r}: "
                f"route_key() returned {key!r}."
            )
        return f"{type(scope).__qualname__}:{key}"

    route_key_fn = getattr(scope, "route_key", None)
    if callable(route_key_fn):
        key = route_key_fn()
        if isinstance(key, (str, int, UUID)) and not isinstance(key, bool):
            return f"{type(scope).__qualname__}:{key}"
        raise TypeError(
            f"Cannot serialize feature scope {type(scope).__qualname__!r}: "
            f"route_key() returned unsupported key {key!r}."
        )

    if hasattr(scope, "id"):
        obj_id = scope.id
        if isinstance(obj_id, (str, int, UUID)) and not isinstance(obj_id, bool):
            return f"{type(scope).__qualname__}:{obj_id}"
        raise TypeError(
            f"Cannot serialize feature scope {type(scope).__qualname__!r}: "
            f"id attribute must be str, int, or UUID, got {obj_id!r}."
        )

    raise TypeError(
        f"Cannot serialize feature scope of type {type(scope).__qualname__!r}. "
        "Implement FeatureScope.feature_scope_id(), RouteKeyable.route_key(), "
        "or pass None, str, int, or a model with an id."
    )
