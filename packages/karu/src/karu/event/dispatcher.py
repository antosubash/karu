"""Minimal in-process event dispatcher with per-instance mute contexts."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import Any

from karu._internal.scope import after_commit as schedule_after_commit
from karu._internal.scope import current_tx, require_app

type Listener = Callable[[Any], Awaitable[Any] | Any]

__all__ = [
    "Dispatcher",
    "Listener",
    "ListenerRegistration",
    "dispatch",
    "has_listeners",
    "muted",
]


@dataclass(frozen=True, slots=True)
class ListenerRegistration:
    """Immutable record of a registered event listener."""

    event_type: type[Any]
    handler: Listener
    after_commit: bool = False


def _type_hierarchy(event_type: type[Any]) -> frozenset[type[Any]]:
    return frozenset(cls for cls in event_type.__mro__ if cls is not object)


class Dispatcher:
    """Per-app event dispatcher backed by an instance-scoped ContextVar mute stack.

    Listeners registered with ``after_commit=False`` run at dispatch time.
    Listeners registered with ``after_commit=True`` (or ``listen_after_commit``)
    defer until the outermost active transaction commits when dispatched inside
    a transaction, and run immediately otherwise.
    """

    def __init__(self) -> None:
        self._registrations: list[ListenerRegistration] = []
        self._muted: contextvars.ContextVar[tuple[frozenset[type[Any]] | None, ...]] = (
            contextvars.ContextVar(f"karu_event_muted_{id(self)}", default=())
        )

    def listen(
        self,
        event_type: type[Any],
        handler: Listener,
        *,
        after_commit: bool = False,
    ) -> None:
        """Register a listener for event_type and its subclasses.

        Runs at dispatch time by default (``after_commit=False``). Pass
        ``after_commit=True`` (or call ``listen_after_commit``) to defer
        execution until transaction commit.
        """
        self._registrations.append(
            ListenerRegistration(
                event_type=event_type,
                handler=handler,
                after_commit=after_commit,
            )
        )

    def listen_after_commit(self, event_type: type[Any], handler: Listener) -> None:
        """Register a listener that defers until the active transaction commits."""
        self.listen(event_type, handler, after_commit=True)

    def listen_at_dispatch(self, event_type: type[Any], handler: Listener) -> None:
        """Register a listener that always runs immediately at dispatch time."""
        self.listen(event_type, handler, after_commit=False)

    def registrations(self) -> tuple[ListenerRegistration, ...]:
        """Return an immutable snapshot of all registered listeners."""
        return tuple(self._registrations)

    def has_listeners(self, event_type: type[Any]) -> bool:
        """Return True if any listener matches event_type or its superclasses."""
        hierarchy = _type_hierarchy(event_type)
        return any(reg.event_type in hierarchy for reg in self._registrations)

    def is_muted(self, event_type: type[Any]) -> bool:
        """Return True if event_type (or all events) is muted in the current context."""
        stack = self._muted.get()
        if not stack:
            return False
        hierarchy = _type_hierarchy(event_type)
        for spec in stack:
            if spec is None:
                return True
            if any(muted_type in hierarchy for muted_type in spec):
                return True
        return False

    async def dispatch(self, event: Any) -> None:
        """Dispatch event to matching listeners in registration order."""
        event_type = type(event)
        if self.is_muted(event_type):
            return
        hierarchy = _type_hierarchy(event_type)
        matches = tuple(reg for reg in self._registrations if reg.event_type in hierarchy)
        in_tx = current_tx() is not None
        for reg in matches:
            if reg.after_commit and in_tx:

                def _run(_h: Listener = reg.handler, _e: Any = event) -> Awaitable[Any] | Any:
                    return _h(_e)

                schedule_after_commit(_run)
            else:
                result = reg.handler(event)
                if inspect.isawaitable(result):
                    await result

    @contextlib.contextmanager
    def muted(self, *event_types: type[Any]) -> Generator[None]:
        """Mute matching event types (or all events when omitted) in this context."""
        spec: frozenset[type[Any]] | None = None if not event_types else frozenset(event_types)
        token = self._muted.set((*self._muted.get(), spec))
        try:
            yield
        finally:
            self._muted.reset(token)


async def dispatch(event: Any) -> None:
    """Dispatch an event on the active application's event dispatcher."""
    dispatcher: Dispatcher = require_app("karu.event.dispatch").events
    await dispatcher.dispatch(event)


def has_listeners(event_type: type[Any]) -> bool:
    """Return True if the active application has listeners for event_type."""
    dispatcher: Dispatcher = require_app("karu.event.has_listeners").events
    return dispatcher.has_listeners(event_type)


@contextlib.contextmanager
def muted(*event_types: type[Any]) -> Generator[None]:
    """Mute event types (or all events) on the active application's dispatcher."""
    dispatcher: Dispatcher = require_app("karu.event.muted").events
    with dispatcher.muted(*event_types):
        yield
