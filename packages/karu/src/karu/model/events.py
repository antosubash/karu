"""Model lifecycle events, hooks, and ContextVar-scoped mute control."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from karu._internal.scope import current_unit

__all__ = [
    "Created",
    "Creating",
    "Deleted",
    "Deleting",
    "Restored",
    "Restoring",
    "Saved",
    "Saving",
    "Updated",
    "Updating",
    "fire_hook",
    "is_muted",
    "muted",
]


@dataclass(frozen=True, slots=True)
class Creating:
    model: Any


@dataclass(frozen=True, slots=True)
class Created:
    model: Any


@dataclass(frozen=True, slots=True)
class Updating:
    model: Any


@dataclass(frozen=True, slots=True)
class Updated:
    model: Any


@dataclass(frozen=True, slots=True)
class Saving:
    model: Any


@dataclass(frozen=True, slots=True)
class Saved:
    model: Any


@dataclass(frozen=True, slots=True)
class Deleting:
    model: Any


@dataclass(frozen=True, slots=True)
class Deleted:
    model: Any


@dataclass(frozen=True, slots=True)
class Restoring:
    model: Any


@dataclass(frozen=True, slots=True)
class Restored:
    model: Any


_muted_models: contextvars.ContextVar[tuple[frozenset[type[Any]] | None, ...]] = (
    contextvars.ContextVar("karu_model_muted", default=())
)


@contextlib.contextmanager
def muted(*model_types: type[Any]) -> Generator[None]:
    """Suppress model hooks and lifecycle events in the current async context."""
    spec: frozenset[type[Any]] | None = None if not model_types else frozenset(model_types)
    token = _muted_models.set((*_muted_models.get(), spec))
    try:
        yield
    finally:
        _muted_models.reset(token)


def is_muted(model_cls: type[Any]) -> bool:
    """Return True if hooks and events are muted for model_cls in this context."""
    stack = _muted_models.get()
    if not stack:
        return False
    mro = model_cls.__mro__
    for spec in stack:
        if spec is None:
            return True
        if any(muted_cls in mro for muted_cls in spec):
            return True
    return False


async def fire_hook(instance: Any, hook_name: str, event_obj: Any) -> None:
    """Invoke an optional model hook method and dispatch event_obj on the active App."""
    if is_muted(type(instance)):
        return
    hook = getattr(instance, hook_name, None)
    if callable(hook):
        result = hook()
        if inspect.isawaitable(result):
            await result
    unit = current_unit()
    if unit is None:
        return
    dispatcher = getattr(unit.app, "events", None)
    if dispatcher is not None:
        await dispatcher.dispatch(event_obj)
