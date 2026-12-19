"""Instance-scoped EventFake helper for asserting dispatched events in tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Self

from karu.event.dispatcher import Dispatcher, InterceptorFn

__all__ = ["EventFake"]


class EventFake:
    """Record dispatched events on a single Dispatcher and restore cleanly on exit."""

    def __init__(
        self,
        dispatcher: Dispatcher,
        *,
        except_: Sequence[type[Any]] = (),
    ) -> None:
        self._dispatcher = dispatcher
        self._except = tuple(except_)
        self._previous: InterceptorFn | None = None
        self._events: list[Any] = []
        self._active = False

    def __enter__(self) -> Self:
        self._previous = self._dispatcher.interceptor
        self._dispatcher.set_interceptor(self._intercept)
        self._active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._active:
            self._dispatcher.set_interceptor(self._previous)
            self._previous = None
            self._active = False

    def _intercept(self, event: Any) -> bool:
        self._events.append(event)
        if self._except and isinstance(event, self._except):
            if self._previous is not None:
                return self._previous(event)
            return True
        return False

    def dispatched(self, event_type: type[Any] | None = None) -> list[Any]:
        """Return recorded events, optionally filtered by ``isinstance(event, event_type)``."""
        if event_type is None:
            return list(self._events)
        return [ev for ev in self._events if isinstance(ev, event_type)]

    def assert_dispatched(
        self,
        event_type: type[Any],
        predicate: Callable[[Any], bool] | None = None,
    ) -> None:
        """Assert at least one matching event (and optionally predicate match) was dispatched."""
        matches = self.dispatched(event_type)
        if predicate is not None:
            matches = [ev for ev in matches if predicate(ev)]
        if not matches:
            detail = " matching predicate" if predicate is not None else ""
            raise AssertionError(
                f"Expected event {event_type.__qualname__}{detail} to be dispatched."
            )

    def assert_dispatched_times(self, event_type: type[Any], count: int) -> None:
        """Assert exactly ``count`` events matching ``event_type`` were dispatched."""
        actual = len(self.dispatched(event_type))
        if actual != count:
            raise AssertionError(
                f"Expected event {event_type.__qualname__} to be dispatched {count} time(s), "
                f"got {actual}."
            )

    def assert_not_dispatched(self, event_type: type[Any]) -> None:
        """Assert no event matching ``event_type`` was dispatched."""
        matches = self.dispatched(event_type)
        if matches:
            raise AssertionError(
                f"Expected event {event_type.__qualname__} not to be dispatched, "
                f"but saw {len(matches)}."
            )

    def assert_nothing_dispatched(self) -> None:
        """Assert no events at all were dispatched."""
        if self._events:
            names = ", ".join(type(ev).__qualname__ for ev in self._events)
            raise AssertionError(f"Expected no events to be dispatched, but saw: {names}.")
