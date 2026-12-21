"""Typed primary-key accessor for persisted models."""

from __future__ import annotations

from typing import Any, overload

from karu.model.meta import model_spec

__all__ = ["key"]


@overload
def key(instance: Any) -> int: ...
@overload
def key[K](instance: Any, as_type: type[K]) -> K: ...
def key(instance: Any, as_type: type[Any] = int) -> Any:
    """Return a saved model's primary key narrowed to as_type (default ``int``).

    Model PKs are declared ``int | None`` (``None`` until inserted); use
    ``model.key(user)`` where a plain ``int`` is needed. Raises ``ValueError`` for an unsaved
    model and ``TypeError`` when the key is not an ``as_type`` (e.g. ``model.key(doc, str)``
    for UUID/ULID keys).
    """
    spec = model_spec(type(instance))
    value = getattr(instance, spec.pk_field, None)
    if value is None:
        raise ValueError(
            f"{type(instance).__name__} has not been saved: its {spec.pk_field!r} key is None."
        )
    if not isinstance(value, as_type) or (as_type is int and isinstance(value, bool)):
        raise TypeError(
            f"{type(instance).__name__}.{spec.pk_field} is {type(value).__name__}, "
            f"not {as_type.__name__}."
        )
    return value
